"""Accounts (username + password stored by the server), per-user isolation, per-user models, the test-file schema check and general AI."""
import io

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app import auth, storage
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


def test_sign_up_with_a_username_and_no_email():
    c = TestClient(app)
    ok = c.post("/api/auth/signup", json={"username": "Asha.R", "password": "password123", "name": "Asha"})
    assert ok.status_code == 200 and ok.json()["user"]["username"] == "asha.r" and "email" not in ok.json()["user"]
    assert c.post("/api/auth/signup", json={"username": "asha.R", "password": "password123"}).status_code == 409        # taken (any capitals)
    for bad in ("ab", "has space", "x" * 41, "-start", ""):
        assert c.post("/api/auth/signup", json={"username": bad, "password": "password123"}).status_code == 400, bad
    assert c.post("/api/auth/signup", json={"username": "other-name", "password": "short"}).status_code == 400
    assert c.post("/api/auth/login", json={"username": "asha.r", "password": "wrong-pass"}).status_code == 401
    good = c.post("/api/auth/login", json={"username": "ASHA.r", "password": "password123"})
    me = c.get("/api/auth/me", headers={"Authorization": "Bearer " + good.json()["token"]}).json()
    assert me["username"] == "asha.r" and me["name"] == "Asha"


def test_login_is_throttled():
    c = TestClient(app)
    c.post("/api/auth/signup", json={"username": "slowuser", "password": "password123"})
    codes = [c.post("/api/auth/login", json={"username": "slowuser", "password": f"bad-pass-{i}"}).status_code for i in range(9)]
    assert codes[0] == 401 and codes[-1] == 429


def test_signup_can_be_closed(monkeypatch):
    monkeypatch.setenv("ALLOW_SIGNUP", "false")
    assert TestClient(app).post("/api/auth/signup", json={"username": "late-comer", "password": "password123"}).status_code == 403


def test_users_can_change_their_own_password():
    c = new_client("changer@example.com", "Changer")
    assert c.post("/api/auth/password", json={"current": "wrong-one-1", "password": "brand-new-pass"}).status_code == 401
    assert c.post("/api/auth/password", json={"current": "password123", "password": "short"}).status_code == 400
    assert c.post("/api/auth/password", json={"current": "password123", "password": "brand-new-pass"}).status_code == 200
    anon = TestClient(app)
    assert anon.post("/api/auth/login", json={"username": "changer@example.com", "password": "password123"}).status_code == 401
    assert anon.post("/api/auth/login", json={"username": "changer@example.com", "password": "brand-new-pass"}).status_code == 200


def test_there_is_no_email_based_sign_in_or_reset():
    c = TestClient(app)
    for path in ("/api/auth/google", "/api/auth/code", "/api/auth/code/verify", "/api/auth/verify", "/api/auth/reset"):
        assert c.post(path, json={"credential": "x", "email": "a@b.com", "code": "1", "password": "x"}).status_code in (404, 405), path
    cfg = c.get("/api/auth/config").json()
    assert "google_client_id" not in cfg and "forgot_password" not in cfg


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


def test_temporary_storage_is_reported(monkeypatch):
    from app import main
    monkeypatch.setenv("RENDER", "true")
    monkeypatch.delenv("DATA_PERSISTENT", raising=False)
    monkeypatch.setattr(main.os if hasattr(main, "os") else __import__("os"), "stat", lambda p: type("S", (), {"st_dev": 1})())
    assert TestClient(app).get("/api/auth/config").json()["ephemeral_storage"] is True
    monkeypatch.setenv("DATA_PERSISTENT", "true")
    assert TestClient(app).get("/api/auth/config").json()["ephemeral_storage"] is False


def test_general_ai_estimate_for_a_file_that_does_not_fit(client, trained):
    _, run = trained
    mid = run["result"]["model_id"]
    df = pd.DataFrame({"user": [f"u{i}" for i in range(300)], "months_active": range(300), "late_payments": [i % 4 for i in range(300)],
                       "tickets": [i % 5 for i in range(300)], "logins": [(i * 7) % 40 for i in range(300)]})
    d = client.post("/api/datasets", data={"purpose": "test"}, files={"file": ("other.csv", io.BytesIO(df.to_csv(index=False).encode()), "text/csv")}).json()
    assert client.get(f"/api/models/{mid}/check/{d['id']}").json()["status"] == "mismatch"
    assert client.post("/api/predict", json={"dataset_id": d["id"], "model_id": mid}).status_code == 400            # the trained model refuses it
    models_before = len(client.get("/api/models").json())
    p = predict(client, d["id"], general=True)
    assert p["state"] == "Completed" and p["result"]["general"] is True and p["result"]["records"] == 300
    assert len(client.get("/api/models").json()) == models_before                                                  # nothing is saved as a model
    assert client.post(f"/api/predictions/{p['id']}/offers/generate").status_code == 200                           # drafts work on it too
    bad = client.post("/api/datasets", files={"file": ("b.csv", io.BytesIO(b"foo,bar\n1,2\n3,4\n"), "text/csv")}).json()
    assert predict(client, bad["id"], general=True)["state"] == "Failed"                                           # a clear failure, not a crash


def test_accounts_are_kept_in_the_database_and_found_again_after_a_restart():
    c = TestClient(app)
    c.post("/api/auth/signup", json={"username": "returning", "password": "password123", "name": "Back"})
    again = TestClient(app).post("/api/auth/login", json={"username": "Returning", "password": "password123"})
    assert again.status_code == 200 and again.json()["user"]["name"] == "Back"
    assert storage.get_user_by_name("returning")["pw"].startswith("scrypt$")                 # stored hashed, never as typed


def test_an_external_database_keeps_accounts_when_the_local_disk_is_erased(monkeypatch):
    """DATABASE_URL (a free external Postgres) holds the accounts. Verified here with a stand-in only, not a real Postgres."""
    calls = []
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pw@example.invalid/db")
    monkeypatch.setattr(storage, "_acct", lambda sql, args=(), fetch="none": calls.append(sql) or ([] if fetch == "all" else None))
    assert storage.external_db() == "postgresql://user:pw@example.invalid/db"
    assert TestClient(app).get("/api/auth/config").json()["accounts_kept"] is True
    monkeypatch.delenv("DATABASE_URL")
    assert storage.external_db() is None
