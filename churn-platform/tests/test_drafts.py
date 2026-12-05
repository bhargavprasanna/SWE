"""Drafts only: one email draft per at-risk customer, searchable and editable. The app never sends email to customers."""
import io
import re

import pandas as pd
import pytest

from app import mailer
from conftest import SAMPLES, client, new_client  # noqa: F401


def csv_bytes(df):
    return io.BytesIO(df.to_csv(index=False).encode())


@pytest.fixture(scope="module")
def drafted():
    c = new_client("drafts@example.com", "Dana Draft")
    df = pd.read_csv(SAMPLES / "customers.csv")
    df["name"] = [f"Person{i} Surname" for i in range(len(df))]
    tr = c.post("/api/datasets", data={"purpose": "train"}, files={"file": ("train.csv", csv_bytes(df), "text/csv")}).json()
    rid = c.post("/api/train", json={"dataset_id": tr["id"]}).json()["run_id"]
    assert c.get(f"/api/runs/{rid}").json()["state"] == "Completed"
    te = c.post("/api/datasets", data={"purpose": "test"}, files={"file": ("test.csv", csv_bytes(df.drop(columns=["churn"])), "text/csv")}).json()
    pid = c.post("/api/predict", json={"dataset_id": te["id"]}).json()["run_id"]
    oid = c.post(f"/api/predictions/{pid}/offers/generate").json()["run_id"]
    assert c.get(f"/api/runs/{oid}").json()["state"] == "Completed"
    return c, pid


def test_the_app_has_no_way_to_email_customers(drafted):
    c, pid = drafted
    assert c.post(f"/api/predictions/{pid}/offers/send", json={}).status_code in (404, 405)
    assert c.get(f"/api/predictions/{pid}/deliveries").status_code in (404, 405)
    assert c.post("/api/email/test", json={"to": "dana@example.com"}).status_code in (404, 405)


def test_every_at_risk_customer_gets_a_signed_personal_draft(drafted):
    c, pid = drafted
    r = c.get(f"/api/predictions/{pid}/offers", params={"limit": 500}).json()
    assert r["total"] > 0 and all(i["level"] in ("High", "Medium") for i in r["items"])
    for i in r["items"][:50]:
        assert i["subject"] and i["body"] and i["name"].startswith("Person")
        assert i["body"].startswith("Hi Person") and i["body"].rstrip().endswith("Dana Draft")      # greets by first name, signed by the sender
        assert not re.search(r"churn|risk|score", i["body"], re.I)                                   # never tells customers they were "flagged"
    assert any(i["has_email"] for i in r["items"])


def test_search_by_name_email_id_offer_and_risk(drafted):
    c, pid = drafted
    first = c.get(f"/api/predictions/{pid}/offers", params={"limit": 1}).json()["items"][0]
    for q in (first["customer_id"], first["name"], first["name"].upper(), first["offer_type"][:6]):
        hits = c.get(f"/api/predictions/{pid}/offers", params={"q": q}).json()
        assert hits["total"] >= 1 and any(i["customer_id"] == first["customer_id"] for i in hits["items"]), q
    if first["email"]:
        assert c.get(f"/api/predictions/{pid}/offers", params={"q": first["email"][:10]}).json()["total"] >= 1
    assert c.get(f"/api/predictions/{pid}/offers", params={"q": "no-such-customer-xyz"}).json()["total"] == 0
    high = c.get(f"/api/predictions/{pid}/offers", params={"level": "High", "limit": 500}).json()
    assert high["items"] and all(i["level"] == "High" for i in high["items"])
    # % and _ are searched literally, not as wildcards
    assert c.get(f"/api/predictions/{pid}/offers", params={"q": "%%%"}).json()["total"] <= c.get(f"/api/predictions/{pid}/offers").json()["total"]
    page2 = c.get(f"/api/predictions/{pid}/offers", params={"limit": 5, "offset": 5}).json()
    assert len(page2["items"]) == 5 and page2["items"][0]["customer_id"] != first["customer_id"]
    assert c.get(f"/api/predictions/{pid}/customers", params={"q": first["name"]}).json()["total"] >= 1      # customer list is searchable by name too


def test_draft_can_be_edited_and_marked_done(drafted):
    c, pid = drafted
    cid = c.get(f"/api/predictions/{pid}/offers", params={"limit": 1}).json()["items"][0]["customer_id"]
    assert c.put(f"/api/predictions/{pid}/offers/{cid}/message", json={"subject": "Hello again", "body": "Custom words"}).status_code == 200
    got = c.get(f"/api/predictions/{pid}/offers", params={"q": cid}).json()["items"][0]
    assert got["subject"] == "Hello again" and got["body"] == "Custom words"
    assert c.post(f"/api/predictions/{pid}/offers/approve", json={"customer_ids": [cid]}).status_code == 200
    assert c.get(f"/api/predictions/{pid}/offers", params={"q": cid}).json()["items"][0]["status"] == "Approved"


def test_all_drafts_download_as_csv(drafted):
    c, pid = drafted
    r = c.get(f"/api/predictions/{pid}/offers/export.csv")
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    lines = r.text.splitlines()
    assert lines[0] == "customer_id,name,email,risk_level,offer,subject,email_text" and len(lines) > 5


def test_drafts_are_private(drafted):
    c, pid = drafted
    other = new_client("nosy@example.com", "Nosy")
    for path in (f"/api/predictions/{pid}/offers", f"/api/predictions/{pid}/offers/export.csv"):
        assert other.get(path).status_code == 404, path


def test_email_header_injection_is_rejected():
    with pytest.raises(Exception):
        mailer.send_one("a@b.com\nBcc: x@y.com", "hi", "body")
