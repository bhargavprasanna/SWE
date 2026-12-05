"""FR-05: push scores and alerts into the client's CRM, one system at a time.

The first adapter is a signed JSON webhook (works with HubSpot/Salesforce flows, Zapier, Make, n8n or your own endpoint).
New CRMs are added by writing another adapter class with the same send() method.
Only customer ids, scores, risk levels, factors and offer status are sent: never names, emails or phone numbers.
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import socket
import time
from typing import Optional
from urllib.parse import urlparse

import httpx

from . import storage
from .settings import env_bool, env_int
from .storage import J, now


class CrmError(Exception):
    pass


LEVELS = {"Low": 0, "Medium": 1, "High": 2}
BATCH = 200
_transport = None            # tests inject httpx.MockTransport here
_sleep = time.sleep


def set_transport(t) -> None:
    global _transport
    _transport = t


def _host_ips(host: str) -> list:
    return [ai[4][0] for ai in socket.getaddrinfo(host, None)]


def validate_url(url: str) -> str:
    """https only, no credentials in the URL, and no private/local targets (stops server-side request forgery)."""
    u = urlparse((url or "").strip())
    if u.scheme not in ("https", "http") or not u.hostname:
        raise CrmError("Enter a full https:// URL.")
    if u.scheme == "http" and not env_bool("ALLOW_INSECURE_CRM", False):
        raise CrmError("The CRM URL must use https.")
    if u.username or u.password:
        raise CrmError("Do not put credentials in the URL. Use the signing secret instead.")
    if not env_bool("ALLOW_PRIVATE_CRM", False):
        try:
            ips = _host_ips(u.hostname)
        except OSError:
            raise CrmError("That host name could not be resolved.")
        for ip in ips:
            a = ipaddress.ip_address(ip.split("%")[0])
            if a.is_private or a.is_loopback or a.is_link_local or a.is_multicast or a.is_reserved or a.is_unspecified:
                raise CrmError("The CRM URL points to a private or local address, which is not allowed.")
    return u.geturl()


# ------------------------------------------------------------ connection
def get_connection(owner: str) -> Optional[dict]:
    return storage.q1("SELECT * FROM crm_connections WHERE owner=?", (owner,))


def public_connection(owner: str) -> dict:
    c = get_connection(owner)
    return {"configured": False} if not c else {"configured": True, "kind": c["kind"], "host": urlparse(c["url"]).netloc, "has_secret": bool(c["secret"])}


def save_connection(owner: str, url: str, secret: str = "") -> dict:
    url = validate_url(url)
    if len(secret or "") > 200:
        raise CrmError("The signing secret is too long.")
    storage.run_sql("INSERT INTO crm_connections(owner,kind,url,secret,created) VALUES(?,?,?,?,?) ON CONFLICT(owner) DO UPDATE SET url=excluded.url, secret=excluded.secret, kind=excluded.kind",
                    (owner, "webhook", url, secret or "", now()))
    return public_connection(owner)


def delete_connection(owner: str) -> None:
    storage.run_sql("DELETE FROM crm_connections WHERE owner=?", (owner,))


# --------------------------------------------------------------- adapter
class WebhookAdapter:
    kind = "webhook"

    def __init__(self, url: str, secret: str, retries: int):
        self.url, self.secret, self.retries = url, secret, retries

    def send(self, event: str, payload: dict, idem: str) -> int:
        """POST one signed JSON message. Retries 429/5xx/timeouts with back-off; returns the number of attempts used."""
        body = json.dumps(payload, separators=(",", ":"), default=str).encode()
        headers = {"Content-Type": "application/json", "User-Agent": "churn-platform/4.0", "Idempotency-Key": idem, "X-Churn-Event": event}
        if self.secret:
            headers["X-Churn-Signature"] = "sha256=" + hmac.new(self.secret.encode(), body, hashlib.sha256).hexdigest()
        last, wait = "", None
        for attempt in range(1, self.retries + 2):
            wait = None
            try:
                with httpx.Client(timeout=10, follow_redirects=False, transport=_transport) as c:
                    r = c.post(self.url, content=body, headers=headers)
                if r.status_code < 300:
                    return attempt
                last = f"HTTP {r.status_code}"
                if r.status_code not in (408, 425, 429) and r.status_code < 500:
                    raise CrmError(f"The CRM rejected the request ({last}).")
                try:
                    wait = float(r.headers.get("Retry-After", ""))
                except ValueError:
                    wait = None
            except httpx.HTTPError as e:
                last = type(e).__name__
            if attempt <= self.retries:
                _sleep(min(wait if wait is not None else 0.5 * 2 ** (attempt - 1), 8))
        raise CrmError(f"The CRM was unavailable after {self.retries + 1} attempts ({last}). Try again later.")


def _adapter(owner: str) -> WebhookAdapter:
    c = get_connection(owner)
    if not c:
        raise CrmError("Connect a CRM first (Settings, CRM connection).")
    return WebhookAdapter(c["url"], c["secret"], storage.get_config(owner)["max_retries"])


def test_connection(owner: str) -> dict:
    n = _adapter(owner).send("ping", {"event": "ping", "sent_at": now()}, f"ping-{storage.new_id('p')}")
    return {"ok": True, "attempts": n}


# ------------------------------------------------------------------ push
def push_prediction(pid: str, owner: str, min_level: str = "Medium", push_id: str = None) -> dict:
    """Push scores (in batches) and then the alert summary for one prediction run. Records the outcome either way."""
    if min_level not in LEVELS:
        raise CrmError("min_level must be Low, Medium or High.")
    ad = _adapter(owner)
    run = storage.get_run(pid, owner)
    pid_push = push_id or storage.new_id("crm")
    if not push_id:
        storage.run_sql("INSERT INTO crm_pushes(id,run_id,owner,status,attempts,records,detail,created) VALUES(?,?,?,?,?,?,?,?)", (pid_push, pid, owner, "Running", 0, 0, "", now()))
    attempts = sent = 0
    try:
        rows = storage.q("""SELECT a.customer_id,a.plan,a.score,a.level,a.factors,a.clv_band,o.offer_type,o.status AS offer_status,o.rationale
                            FROM assessments a LEFT JOIN offers o ON o.run_id=a.run_id AND o.customer_id=a.customer_id
                            WHERE a.run_id=? ORDER BY a.score DESC""", (pid,))
        recs = [{"customer_id": r["customer_id"], "churn_score": round(r["score"], 4), "risk_level": r["level"], "clv_band": r["clv_band"], "plan": r["plan"],
                 "top_factors": storage.L(r["factors"], []),
                 "offer": {"type": r["offer_type"], "status": r["offer_status"], "justification": r["rationale"]} if r["offer_type"] else None}
                for r in rows if LEVELS.get(r["level"], 0) >= LEVELS[min_level]][:env_int("CRM_PUSH_LIMIT", 20000)]
        batches = [recs[i:i + BATCH] for i in range(0, len(recs), BATCH)]
        meta = {"prediction_id": pid, "model_id": run["model_id"], "generated_at": now(), "min_level": min_level}
        for i, b in enumerate(batches, 1):
            attempts += ad.send("churn_scores", {"event": "churn_scores", **meta, "batch": i, "batches": len(batches), "records": b}, f"{pid}:scores:{i}")
            sent += len(b)
        al = (run["result"] or {}).get("alerts") or {}
        attempts += ad.send("churn_alerts", {"event": "churn_alerts", **meta, "at_risk_count": al.get("at_risk_count", 0), "alert_threshold": al.get("threshold"),
                                             "drift": {k: (al.get("drift") or {}).get(k) for k in ("status", "recommendation")}}, f"{pid}:alerts")
        storage.run_sql("UPDATE crm_pushes SET status='Completed', attempts=?, records=?, detail=?, finished=? WHERE id=?", (attempts, sent, f"{len(batches)} batch(es) and the alert summary delivered", now(), pid_push))
        storage.audit(pid, "crm_push", status="Completed", records=sent, attempts=attempts)
        return {"id": pid_push, "status": "Completed", "records": sent, "attempts": attempts}
    except Exception as e:
        msg = str(e) if isinstance(e, CrmError) else f"Unexpected error: {type(e).__name__}"
        storage.run_sql("UPDATE crm_pushes SET status='Failed', attempts=?, records=?, detail=?, finished=? WHERE id=?", (attempts, sent, msg, now(), pid_push))
        storage.audit(pid, "crm_push", status="Failed", records=sent, reason=msg)
        return {"id": pid_push, "status": "Failed", "records": sent, "attempts": attempts, "detail": msg}
