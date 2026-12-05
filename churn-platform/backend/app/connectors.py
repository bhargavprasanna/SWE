"""Data sources other than CSV upload. Currently: Stripe subscriptions.

Third-party APIs rate-limit and fail, so every call is retried with back-off
(honouring Retry-After) and raises TransientError only after retries are exhausted.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Optional

import httpx
import pandas as pd

from .errors import TransientError, ValidationError

CANCELLED = {"canceled", "unpaid", "incomplete_expired"}
_TEST_TRANSPORT: Optional[httpx.BaseTransport] = None   # tests may inject a mock transport


def _get(client: httpx.Client, path: str, params: dict, retries: int = 4) -> dict:
    for attempt in range(retries + 1):
        try:
            r = client.get(path, params=params)
        except (httpx.TransportError, httpx.TimeoutException) as e:
            if attempt == retries:
                raise TransientError(f"Stripe is unreachable: {e}") from e
            time.sleep(min(2 ** attempt * 0.5, 8)); continue
        if r.status_code == 401:
            raise ValidationError("Stripe rejected the API key. Use a restricted key with read access to Subscriptions and Customers.")
        if r.status_code == 429 or r.status_code >= 500:
            if attempt == retries:
                raise TransientError(f"Stripe is busy (HTTP {r.status_code}). Try again shortly.")
            wait = float(r.headers.get("Retry-After", 2 ** attempt * 0.5) or 1)
            time.sleep(min(wait, 10)); continue
        if r.status_code >= 400:
            raise ValidationError(f"Stripe returned an error ({r.status_code}): {r.text[:200]}")
        return r.json()
    raise TransientError("Stripe request failed")


def fetch_stripe(api_key: str, max_rows: int = 5000, transport: Optional[httpx.BaseTransport] = None) -> pd.DataFrame:
    if not api_key:
        raise ValidationError("Provide a Stripe API key (or set STRIPE_API_KEY on the server).")
    transport = transport or _TEST_TRANSPORT
    rows, after = [], None
    with httpx.Client(base_url="https://api.stripe.com", auth=(api_key, ""), timeout=20, transport=transport) as client:
        while len(rows) < max_rows:
            params = {"status": "all", "limit": 100, "expand[]": "data.customer"}
            if after:
                params["starting_after"] = after
            page = _get(client, "/v1/subscriptions", params)
            for sub in page.get("data", []):
                item = ((sub.get("items") or {}).get("data") or [{}])[0]
                price = item.get("price") or item.get("plan") or {}
                amount = (price.get("unit_amount") if price.get("unit_amount") is not None else price.get("amount")) or 0
                interval = (price.get("recurring") or {}).get("interval") or price.get("interval") or "month"
                monthly = amount * (item.get("quantity") or 1) / 100 / (12 if interval == "year" else 1)
                cust = sub.get("customer") if isinstance(sub.get("customer"), dict) else {"id": sub.get("customer")}
                created = datetime.fromtimestamp(sub.get("created") or 0, tz=timezone.utc)
                end = datetime.fromtimestamp(sub["canceled_at"], tz=timezone.utc) if sub.get("canceled_at") else datetime.now(timezone.utc)
                rows.append({
                    "customer_id": cust.get("id"), "email": cust.get("email") or "", "name": cust.get("name") or "",
                    "plan": price.get("nickname") or price.get("lookup_key") or f"{interval}ly plan",
                    "monthly_charges": round(monthly, 2), "tenure_months": round((end - created).days / 30.4, 1),
                    "payment_past_due": int(sub.get("status") in {"past_due", "unpaid"}),
                    "collection_method": sub.get("collection_method") or "unknown",
                    "has_discount": int(bool(sub.get("discount"))), "churn": int(sub.get("status") in CANCELLED)})
            if not page.get("has_more") or not page.get("data"):
                break
            after = page["data"][-1]["id"]
    if not rows:
        raise ValidationError("No subscriptions were returned by Stripe.")
    return pd.DataFrame(rows).drop_duplicates("customer_id").reset_index(drop=True)
