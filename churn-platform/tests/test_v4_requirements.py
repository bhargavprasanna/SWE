"""Requirements report coverage: roles, FR-02 retraining, FR-04 auto offers + alerts, FR-05 CRM push, performance."""
import hashlib
import hmac
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from app import auth, crm, storage, workflows
from app.main import app
from conftest import SAMPLES, client, new_client, predict, train, upload  # noqa: F401


@pytest.fixture
def crm_calls(monkeypatch):
    """Fake CRM endpoint: records requests; `fail` makes the next N answers 503."""
    state = {"calls": [], "fail": 0, "status": 200}
    monkeypatch.setattr(crm, "_host_ips", lambda h: ["93.184.216.34"] if h.endswith("example.com") else ["10.0.0.5"])
    monkeypatch.setattr(crm, "_sleep", lambda s: None)

    def handler(req):
        state["calls"].append(req)
        if state["fail"] > 0:
            state["fail"] -= 1
            return httpx.Response(503)
        return httpx.Response(state["status"], json={"ok": True})
    crm.set_transport(httpx.MockTransport(handler))
    yield state
    crm.set_transport(None)


def test_admin_role_and_disabling_accounts(monkeypatch):
    monkeypatch.setenv("ADMIN_USERS", "boss@example.com")
    boss, user = new_client("boss@example.com", "Boss"), new_client("worker@example.com", "Worker")
    assert boss.get("/api/auth/me").json()["role"] == "admin" and user.get("/api/auth/me").json()["role"] == "client"
    assert user.get("/api/admin/users").status_code == 403
    rows = boss.get("/api/admin/users").json()
    assert any(r["username"] == "worker@example.com" for r in rows) and all("customers" not in json.dumps(r) for r in rows)
    wid = next(r["id"] for r in rows if r["username"] == "worker@example.com")
    assert boss.post(f"/api/admin/users/{wid}/disable").status_code == 200
    assert user.get("/api/datasets").status_code == 403
    assert TestClient(app).post("/api/auth/login", json={"username": "worker@example.com", "password": "password123"}).status_code == 403
    me = boss.get("/api/auth/me").json()
    assert boss.post(f"/api/admin/users/{me['id']}/disable").status_code == 400
    assert boss.post(f"/api/admin/users/{wid}/enable").status_code == 200 and user.get("/api/datasets").status_code == 200


def test_prediction_reports_performance(client, predicted):
    _, pr = predicted
    perf = client.get(f"/api/runs/{pr['id']}").json()["result"]["performance"]
    assert perf["seconds"] >= 0 and perf["customers_per_second"] > 0 and perf["ms_per_customer"] >= 0


def test_crm_url_is_validated(client, crm_calls):
    for bad in ("http://crm.example.com/h", "https://internal.corp/h", "ftp://crm.example.com", "https://u:p@crm.example.com/h", "nonsense"):
        assert client.put("/api/crm", json={"url": bad, "secret": ""}).status_code == 400, bad
    assert client.get("/api/crm").json() == {"configured": False}


def test_crm_push_sends_signed_minimal_payload_with_retries(client, predicted, crm_calls):
    _, pr = predicted
    assert client.post(f"/api/predictions/{pr['id']}/crm/push", json={}).status_code == 400          # not connected yet
    ok = client.put("/api/crm", json={"url": "https://crm.example.com/hook", "secret": "s3cret"}).json()
    assert ok == {"configured": True, "kind": "webhook", "host": "crm.example.com", "has_secret": True}
    assert client.post("/api/crm/test").json()["ok"]
    crm_calls["calls"].clear()
    assert client.post(f"/api/predictions/{pr['id']}/crm/push", json={"min_level": "High"}).status_code == 200
    log = client.get(f"/api/predictions/{pr['id']}/crm").json()[0]
    assert log["status"] == "Completed" and log["records"] > 0
    first = crm_calls["calls"][0]
    assert first.headers["x-churn-signature"] == "sha256=" + hmac.new(b"s3cret", first.content, hashlib.sha256).hexdigest()
    assert first.headers["idempotency-key"] == f"{pr['id']}:scores:1"
    sent = b"".join(c.content for c in crm_calls["calls"]).decode()
    assert "@" not in sent and "email" not in sent                                                  # no contact details leave the platform
    assert all(r["risk_level"] == "High" for r in json.loads(first.content)["records"])
    assert json.loads(crm_calls["calls"][-1].content)["event"] == "churn_alerts"
    # transient failures are retried; a permanent outage is recorded as Failed; 4xx is not retried
    crm_calls["calls"].clear(); crm_calls["fail"] = 2
    client.post(f"/api/predictions/{pr['id']}/crm/push", json={"min_level": "High"})
    assert client.get(f"/api/predictions/{pr['id']}/crm").json()[0]["status"] == "Completed"
    crm_calls["calls"].clear(); crm_calls["fail"] = 99
    client.post(f"/api/predictions/{pr['id']}/crm/push", json={})
    down = client.get(f"/api/predictions/{pr['id']}/crm").json()[0]
    assert down["status"] == "Failed" and "unavailable" in down["detail"] and len(crm_calls["calls"]) == 4
    crm_calls["fail"], crm_calls["status"] = 0, 401
    client.post(f"/api/predictions/{pr['id']}/crm/push", json={})
    assert "rejected" in client.get(f"/api/predictions/{pr['id']}/crm").json()[0]["detail"]
    other = new_client("crm-other@example.com", "Other")                                             # another client cannot use or see it
    assert other.get("/api/crm").json() == {"configured": False}
    assert other.post(f"/api/predictions/{pr['id']}/crm/push", json={}).status_code == 404
    assert client.delete("/api/crm").json() == {"configured": False}


def test_automation_drafts_offers_and_pushes_crm_but_never_sends(client, trained, crm_calls):
    c = new_client("auto@example.com", "Auto")
    ds = upload(c, "customers.csv"); train(c, ds["id"]); te = upload(c, "customers_no_labels.csv")
    c.put("/api/crm", json={"url": "https://crm.example.com/hook", "secret": ""})
    assert c.post("/api/config", json={"auto_offers": 1, "crm_auto_push": 1}).json()["auto_offers"] == 1
    p = predict(c, te["id"])
    au = p["result"]["automation"]
    assert au["offers"]["state"] == "Completed" and au["crm"]["status"] == "Completed"
    offers = c.get(f"/api/predictions/{p['id']}/offers").json()
    assert offers and {o["status"] for o in (offers["items"] if isinstance(offers, dict) else offers)} == {"Pending"}   # drafted, not approved or sent
    assert any(e["event"] == "auto_offers_triggered" and "justification" in e for e in c.get(f"/api/runs/{p['id']}/audit").json())
    assert c.post("/api/config", json={"auto_offers": 2}).status_code == 400 and c.post("/api/config", json={"retrain_days": 999}).status_code == 400


def test_scheduled_and_drift_retraining_need_newer_labelled_data():
    c = new_client("retrain@example.com", "Retrain")
    uid = storage.get_user_by_email("retrain@example.com")["id"]
    ds = upload(c, "customers.csv"); assert train(c, ds["id"])["state"] == "Completed"
    c.post("/api/config", json={"auto_retrain": 1, "retrain_days": 7})
    assert workflows.maybe_retrain(uid, "drift detected")["started"] is False                         # same data: nothing to learn
    assert workflows.scheduled_retrains() == []                                                       # trained moments ago
    old = (datetime.now(timezone.utc) - timedelta(days=10)).isoformat(timespec="seconds")
    for t in ("runs", "models", "datasets"):
        storage.run_sql(f"UPDATE {t} SET created=? WHERE owner=?", (old, uid))
    assert workflows.scheduled_retrains()[0]["started"] is False                                      # due, but no newer file yet
    upload(c, "customers.csv")                                                                        # fresh labelled data arrives
    out = workflows.scheduled_retrains()
    assert out[0]["started"] and out[0]["state"] == "Completed" and len(c.get("/api/models").json()) == 2
    assert workflows.scheduled_retrains() == []


def test_alert_email_goes_only_to_the_account_owner():
    from app import agents
    a = new_client("alerts@example.com", "Alerts")
    uid = storage.get_user_by_email("alerts@example.com")["id"]
    n = agents.MonitorAgent._notify({"owner": uid, "run_id": "r"}, {"at_risk_count": 3, "threshold": .6, "items": [], "drift": {"status": "stable", "recommendation": ""}})
    assert n["sent"] and n["to"] == "alerts@example.com"
