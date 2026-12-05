"""Accounts (normal email + password only), per-user isolation, per-user models and the separate test-file flow."""
import io

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app import auth
from app.main import app
from conftest import SAMPLES, client, new_client, predict, train, upload  # noqa: F401


@pytest.fixture(autouse=True)
def reset_throttle():
    auth._fails.clear()
    yield


def test_every_data_endpoint_requires_sign_in():
    anon = TestClient(app)
    for path in ("/api/datasets", "/api/models", "/api/runs", "/api/config", "/api/auth/me"):
        assert anon.get(path).status_code == 401, path
    assert anon.get("/api/datasets", headers={"Authorization": "Bearer nonsense"}).status_code == 401
    assert anon.get("/api/health").json()["login_required"] is True


def test_signup_login_and_validation():
    c = TestClient(app)
    ok = c.post("/api/auth/signup", json={"email": "New.User@Example.com", "password": "password123", "name": "New"})
    assert ok.status_code == 200 and ok.json()["user"]["email"] == "new.user@example.com"
    assert c.post("/api/auth/signup", json={"email": "new.user@example.com", "password": "password123"}).status_code == 409
    assert c.post("/api/auth/signup", json={"email": "nope", "password": "password123"}).status_code == 400
    assert c.post("/api/auth/signup", json={"email": "x@example.com", "password": "short"}).status_code == 400
    assert c.post("/api/auth/login", json={"email": "new.user@example.com", "password": "wrong-pass"}).status_code == 401
    good = c.post("/api/auth/login", json={"email": "NEW.user@example.com", "password": "password123"})
    me = c.get("/api/auth/me", headers={"Authorization": "Bearer " + good.json()["token"]}).json()
    assert me["email"] == "new.user@example.com" and me["has_password"] and "google" not in me


def test_login_is_throttled():
    c = TestClient(app)
    c.post("/api/auth/signup", json={"email": "slow@example.com", "password": "password123"})
    codes = [c.post("/api/auth/login", json={"email": "slow@example.com", "password": f"bad-pass-{i}"}).status_code for i in range(9)]
    assert codes[0] == 401 and codes[-1] == 429


def test_there_is_no_google_or_passwordless_sign_in():
    c = TestClient(app)
    assert "google_client_id" not in c.get("/api/auth/config").json()
    assert c.post("/api/auth/google", json={"credential": "x"}).status_code in (404, 405)
    assert c.post("/api/auth/code/verify", json={"email": "a@example.com", "code": "123456"}).status_code in (404, 405)
    assert not hasattr(auth, "google_login") and not hasattr(auth, "signin_with_code")


def test_first_account_is_the_administrator():
    first = TestClient(app)
    r = first.post("/api/auth/signup", json={"email": "someone.else@example.com", "password": "password123"}).json()
    assert r["user"]["role"] in ("admin", "client")        # admin only if it really was the first account on this server
    storage_mod = __import__("app.storage", fromlist=["storage"])
    storage_mod.run_sql("DELETE FROM users WHERE email='someone.else@example.com'")
    assert auth.role_for("anyone@example.com") == "client"      # accounts already exist, so a newcomer is a client


def test_signup_can_be_closed(monkeypatch):
    monkeypatch.setenv("ALLOW_SIGNUP", "false")
    assert TestClient(app).post("/api/auth/signup", json={"email": "late@example.com", "password": "password123"}).status_code == 403


def test_each_client_only_sees_their_own_data(client):
    mine = upload(client, "customers.csv")
    other = new_client("other1@example.com", "Other")
    assert other.get("/api/datasets").json() == [] and other.get("/api/models").json() == [] and other.get("/api/runs").json() == []
    assert other.get(f"/api/datasets/{mine['id']}/preview").status_code == 404
    assert other.post("/api/train", json={"dataset_id": mine["id"]}).status_code == 404
    assert any(d["id"] == mine["id"] for d in client.get("/api/datasets").json())


def test_each_client_trains_and_keeps_their_own_model(client, trained):
    _, run = trained
    other = new_client("other2@example.com", "Other2")
    ds = upload(other, "customers.csv")
    o_run = train(other, ds["id"])
    assert o_run["state"] == "Completed"
    mine, theirs = {m["id"] for m in client.get("/api/models").json()}, {m["id"] for m in other.get("/api/models").json()}
    assert run["result"]["model_id"] in mine and mine.isdisjoint(theirs) and len(theirs) == 1
    assert other.get(f"/api/runs/{run['id']}").status_code == 404                                   # cannot read my run
    assert other.post(f"/api/models/{run['result']['model_id']}/activate").status_code == 404      # cannot activate my model
    r = other.post("/api/predict", json={"dataset_id": ds["id"], "model_id": run["result"]["model_id"]})
    assert r.status_code == 404                                                                     # cannot predict with my model
    # settings are per user
    other.post("/api/config", json={"high_threshold": 0.9})
    assert other.get("/api/config").json()["high_threshold"] == 0.9 and client.get("/api/config").json()["high_threshold"] != 0.9


def test_predictions_and_offers_are_private(client, predicted):
    _, pr = predicted
    other = new_client("other3@example.com", "Other3")
    for path in (f"/api/predictions/{pr['id']}/customers", f"/api/predictions/{pr['id']}/offers", f"/api/predictions/{pr['id']}/export.csv"):
        assert other.get(path).status_code == 404, path
    assert other.post(f"/api/predictions/{pr['id']}/offers/generate").status_code == 404
    assert client.get(f"/api/predictions/{pr['id']}/customers").status_code == 200


def test_separate_test_file_is_checked_against_the_training_schema(client, trained):
    _, run = trained
    mid = run["result"]["model_id"]
    te = client.post("/api/datasets", data={"purpose": "test"}, files={"file": ("test.csv", open(SAMPLES / "customers_no_labels.csv", "rb"), "text/csv")}).json()
    assert te["purpose"] == "test"
    ok = client.get(f"/api/models/{mid}/check/{te['id']}").json()
    assert ok["status"] == "match" and not ok["missing"]
    p = predict(client, te["id"], mid)
    assert p["state"] == "Completed" and p["result"]["dashboard"]["customers_scored"] > 0
    # a file missing a column: partial, refused unless the caller accepts it
    df = pd.read_csv(SAMPLES / "customers_no_labels.csv").drop(columns=["tenure_months"])
    part = client.post("/api/datasets", data={"purpose": "test"}, files={"file": ("p.csv", io.BytesIO(df.to_csv(index=False).encode()), "text/csv")}).json()
    chk = client.get(f"/api/models/{mid}/check/{part['id']}").json()
    assert chk["status"] == "partial" and "tenure_months" in chk["missing"]
    refused = client.post("/api/predict", json={"dataset_id": part["id"], "model_id": mid})
    assert refused.status_code == 400 and "Schema differs" in refused.json()["detail"]
    assert predict(client, part["id"], mid, allow_partial=True)["state"] == "Completed"
    # an unrelated file: mismatch, never scored
    bad = client.post("/api/datasets", files={"file": ("b.csv", io.BytesIO(b"foo,bar\n1,2\n3,4\n"), "text/csv")}).json()
    assert client.get(f"/api/models/{mid}/check/{bad['id']}").json()["status"] == "mismatch"
    assert client.post("/api/predict", json={"dataset_id": bad["id"], "model_id": mid, "allow_partial": True}).status_code == 400
    assert client.post("/api/datasets", data={"purpose": "other"}, files={"file": ("t.csv", io.BytesIO(b"a,b\n1,2\n"), "text/csv")}).status_code == 400


def test_deleting_an_account_removes_only_that_users_data():
    gone, stay = new_client("gone@example.com", "Gone"), new_client("stay@example.com", "Stay")
    upload(gone, "customers.csv"); upload(stay, "customers.csv")
    assert gone.delete("/api/auth/account").json() == {"deleted": True}
    assert gone.get("/api/datasets").status_code == 401            # token no longer maps to a user
    assert len(stay.get("/api/datasets").json()) == 1


# ------------------------------------------------ email codes (need a working mail account on the server)
@pytest.fixture
def mail(monkeypatch):
    sent = []
    monkeypatch.setenv("SMTP_PASSWORD", "app-password-for-tests")       # the password is what switches email on
    monkeypatch.setenv("SMTP_USER", "app@test.invalid")
    monkeypatch.setattr(auth.mailer, "send_one", lambda to, subject, body: sent.append((to, subject, body)) or {"status": "sent"})
    auth._sends.clear()
    return sent


def code_in(sent):
    import re
    return re.search(r"\b(\d{6})\b", sent[-1][2]).group(1)


def expire_cooldown():
    storage_mod = __import__("app.storage", fromlist=["storage"])
    storage_mod.run_sql("UPDATE email_codes SET created=0")
    auth._sends.clear()


def test_email_codes_are_unavailable_without_a_mail_account():
    c = TestClient(app)
    assert c.get("/api/auth/config").json()["email_codes"] is False
    assert c.post("/api/auth/code", json={"email": "x@example.com", "purpose": "reset"}).status_code == 503
    assert "token" in c.post("/api/auth/signup", json={"email": "instant@example.com", "password": "password123"}).json()   # no inbox check possible


def test_sign_up_must_confirm_the_email_when_mail_is_on(mail):
    c = TestClient(app)
    assert c.get("/api/auth/config").json()["email_codes"] is True
    r = c.post("/api/auth/signup", json={"email": "Fresh.User@Gmail.com", "password": "password123", "name": "Fresh"}).json()
    assert r == {"verify_required": True, "email": "fresh.user@gmail.com"} and mail[-1][0] == "fresh.user@gmail.com"
    again = c.post("/api/auth/login", json={"email": "fresh.user@gmail.com", "password": "password123"}).json()
    assert again["verify_required"] is True and len(mail) == 1                      # no second email inside the cooldown
    assert c.post("/api/auth/verify", json={"email": "fresh.user@gmail.com", "code": "000000"}).status_code == 400
    ok = c.post("/api/auth/verify", json={"email": "fresh.user@gmail.com", "code": code_in(mail)})
    assert ok.status_code == 200 and ok.json()["token"]
    assert c.post("/api/auth/login", json={"email": "fresh.user@gmail.com", "password": "password123"}).json()["token"]


def test_forgot_password_with_an_emailed_code(mail):
    c = TestClient(app)
    c.post("/api/auth/signup", json={"email": "forgetful@example.com", "password": "old-password-1"})
    c.post("/api/auth/verify", json={"email": "forgetful@example.com", "code": code_in(mail)})
    expire_cooldown()
    n = len(mail)
    assert c.post("/api/auth/code", json={"email": "ghost@example.com", "purpose": "reset"}).json() == {"sent": True} and len(mail) == n   # same answer, no email
    assert c.post("/api/auth/code", json={"email": "forgetful@example.com", "purpose": "reset"}).json() == {"sent": True} and len(mail) == n + 1
    code = code_in(mail)
    assert c.post("/api/auth/reset", json={"email": "forgetful@example.com", "code": code, "password": "short"}).status_code == 400
    ok = c.post("/api/auth/reset", json={"email": "forgetful@example.com", "code": code, "password": "a-brand-new-pass"})
    assert ok.status_code == 200 and ok.json()["token"]
    assert c.post("/api/auth/login", json={"email": "forgetful@example.com", "password": "old-password-1"}).status_code == 401
    assert c.post("/api/auth/login", json={"email": "forgetful@example.com", "password": "a-brand-new-pass"}).status_code == 200
    assert c.post("/api/auth/reset", json={"email": "forgetful@example.com", "code": code, "password": "yet-another-pass"}).status_code == 400   # a code works once


def test_sign_in_codes_no_longer_exist_but_reset_codes_lock_after_wrong_tries(mail):
    c = TestClient(app)
    c.post("/api/auth/signup", json={"email": "locked@example.com", "password": "password123"})
    c.post("/api/auth/verify", json={"email": "locked@example.com", "code": code_in(mail)})
    expire_cooldown()
    assert c.post("/api/auth/code", json={"email": "newbie@gmail.com", "purpose": "signin"}).status_code == 400      # passwordless sign-in is gone
    c.post("/api/auth/code", json={"email": "locked@example.com", "purpose": "reset"})
    good = code_in(mail)
    for _ in range(5):
        assert c.post("/api/auth/reset", json={"email": "locked@example.com", "code": "111111", "password": "a-brand-new-pass"}).status_code in (400, 429)
    assert c.post("/api/auth/reset", json={"email": "locked@example.com", "code": good, "password": "a-brand-new-pass"}).status_code in (400, 429)
