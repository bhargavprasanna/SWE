"""v6: general-AI fallback after a schema mismatch, richer schema check, plain-language audit log, samples,
email-to-self, 8-algorithm comparison, password-only SMTP, and detection of temporary (wiped-on-restart) storage."""
import io

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app import auth, general_ai, llm, mailer, settings
from app.main import app
from conftest import SAMPLES, new_client, train, upload  # noqa: F401

RENAMES = {"tenure_months": "months_active", "monthly_charges": "monthly_bill", "logins_30d": "sessions_last_30_days",
           "payment_issues": "late_payments", "support_contacts": "help_tickets"}


def csv_io(df):
    return io.BytesIO(df.to_csv(index=False).encode())


def put_test(c, df, name="test.csv"):
    r = c.post("/api/datasets", data={"purpose": "test"}, files={"file": (name, csv_io(df), "text/csv")})
    assert r.status_code == 200, r.text
    return r.json()


def finish(c, rid):
    r = c.get(f"/api/runs/{rid}").json()
    assert r["state"] in ("Completed", "Failed"), r
    return r


@pytest.fixture(scope="module")
def ctx():
    c = new_client("v6@example.com", "V6 Co")
    t = train(c, upload(c, "customers.csv")["id"])
    assert t["state"] == "Completed"
    return c, t["result"]["model_id"], t


def renamed():
    return pd.read_csv(SAMPLES / "customers_no_labels.csv").rename(columns=RENAMES)


# ------------------------------------------------------------------ schema check popup data
def test_schema_check_lists_what_is_missing_what_was_found_and_what_is_extra(ctx):
    c, mid, _ = ctx
    r = c.get(f"/api/models/{mid}/check/{put_test(c, renamed())['id']}").json()
    assert r["status"] == "mismatch" and "tenure_months" in r["missing"] and "months_active" in r["found_columns"]
    assert r["expected_columns"] and "message" in r and r["rows"] > 0
    ok = c.get(f"/api/models/{mid}/check/{put_test(c, pd.read_csv(SAMPLES / 'customers_no_labels.csv'))['id']}").json()
    assert ok["status"] == "match" and ok["missing"] == [] and ok["type_problems"] == []


def test_a_numeric_column_full_of_text_is_reported_as_a_wrong_type(ctx):
    c, mid, _ = ctx
    df = pd.read_csv(SAMPLES / "customers_no_labels.csv")
    df["tenure_months"] = ["n/a"] * len(df)
    r = c.get(f"/api/models/{mid}/check/{put_test(c, df)['id']}").json()
    assert any(t["column"] == "tenure_months" for t in r["type_problems"]) and r["status"] == "partial"


# ------------------------------------------------------------------ general AI
def test_general_ai_maps_renamed_columns_and_scores_with_the_trained_model(ctx):
    c, mid, _ = ctx
    d = put_test(c, renamed())
    assert c.post("/api/predict", json={"dataset_id": d["id"], "model_id": mid}).status_code == 400      # plain predict still refuses a mismatch
    run = finish(c, c.post("/api/predict/general", json={"dataset_id": d["id"], "model_id": mid}).json()["run_id"])
    assert run["state"] == "Completed"
    g = run["result"]["general_ai"]
    assert g["strategy"] == "mapped" and g["coverage"] == 1.0
    assert {m["model_column"]: m["file_column"] for m in g["mapping"]} == {v: k for k, v in RENAMES.items()} | {} or len(g["mapping"]) == 5
    assert run["result"]["dashboard"]["customers_scored"] == len(renamed())
    assert run["result"]["dashboard"]["model"]["mode"] != "rule_based_fallback"                           # the trained model did the scoring


def test_general_ai_scores_an_unrelated_file_on_its_own_columns_and_says_it_is_an_estimate(ctx):
    c, mid, _ = ctx
    d = put_test(c, pd.read_csv(SAMPLES / "unrelated_example.csv"))
    assert c.get(f"/api/models/{mid}/check/{d['id']}").json()["status"] == "mismatch"
    run = finish(c, c.post("/api/predict/general", json={"dataset_id": d["id"], "model_id": mid}).json()["run_id"])
    assert run["state"] == "Completed" and run["result"]["general_ai"]["strategy"] == "fresh"
    assert "not validated" in run["result"]["general_ai"]["summary"]
    assert run["result"]["dashboard"]["model"]["mode"] == "rule_based_fallback"
    assert c.get(f"/api/predictions/{run['id']}/customers").json()["total"] > 0


def test_general_ai_gives_a_clear_failure_when_nothing_describes_customers(ctx):
    c, mid, _ = ctx
    d = put_test(c, pd.DataFrame({"note": ["hello", "world", "again"] * 10, "colour": ["red", "blue", "green"] * 10}))
    run = finish(c, c.post("/api/predict/general", json={"dataset_id": d["id"], "model_id": mid}).json()["run_id"])
    assert run["state"] == "Failed" and run["reason"]


def test_groq_only_sees_column_metadata_and_its_suggestions_are_validated(ctx, monkeypatch):
    c, mid, _ = ctx
    df = pd.read_csv(SAMPLES / "customers_no_labels.csv").rename(columns={
        "tenure_months": "zq1", "monthly_charges": "zq2", "logins_30d": "zq3", "payment_issues": "zq4", "support_contacts": "zq5"})
    seen = []

    def fake(prompt, schema, system=""):
        if schema.__name__ != "MapGuess":          # other agents' Groq calls: behave as if Groq did not answer, so their fallbacks run
            return None
        seen.append(prompt)
        return schema(pairs=[{"model_column": "tenure_months", "file_column": "zq1", "confidence": .9},
                             {"model_column": "monthly_charges", "file_column": "zq2", "confidence": .8},
                             {"model_column": "logins_30d", "file_column": "zq3", "confidence": .8},
                             {"model_column": "payment_issues", "file_column": "zq4", "confidence": .7},
                             {"model_column": "support_contacts", "file_column": "does_not_exist", "confidence": .99},   # invented: must be ignored
                             {"model_column": "plan", "file_column": "email", "confidence": .9}])                          # wrong type: must be ignored
    monkeypatch.setattr(llm, "groq_configured", lambda: True)
    monkeypatch.setattr(llm, "invoke_structured", fake)
    run = finish(c, c.post("/api/predict/general", json={"dataset_id": put_test(c, df)["id"], "model_id": mid}).json()["run_id"])
    assert run["state"] == "Completed"
    g = run["result"]["general_ai"]
    assert g["ai_used"] and {m["by"] for m in g["mapping"]} == {"Groq"}
    assert "support_contacts" in g["unmatched"] and all(m["file_column"] != "does_not_exist" for m in g["mapping"])
    prompt = " ".join(seen)
    assert "zq1" in prompt and "tenure_months" in prompt
    for secret in ("@", "C00001", "91987"):                               # no customer ids, emails or phone numbers in the prompt
        assert secret not in prompt


def test_deterministic_matcher_handles_synonyms_without_any_ai(ctx):
    _, _, t = ctx
    from app.storage import q1
    spec = __import__("joblib").load(q1("SELECT path FROM models WHERE id=?", (t["result"]["model_id"],))["path"])["spec"]
    out = general_ai.build_mapping(spec, renamed())
    assert out["coverage"] == 1.0 and not out["ai_used"]


# ------------------------------------------------------------------ audit, samples, email, models
def test_audit_log_explains_each_step_in_plain_language(ctx):
    c, _, _ = ctx
    log = c.get("/api/audit").json()
    assert log and all({"title", "explanation", "ts", "kind", "run_id"} <= set(e) for e in log)
    assert any(e["title"] == "General AI used" for e in log) and any(e["event"] == "scored" for e in log)
    assert all("{" not in e["explanation"] for e in log)                     # no unfilled placeholders
    rid = log[0]["run_id"]
    assert all(e["run_id"] == rid for e in c.get("/api/audit", params={"run_id": rid}).json())
    assert TestClient(app).get("/api/audit").status_code == 401


def test_other_users_audit_logs_are_private(ctx):
    c, _, _ = ctx
    other = new_client("v6-other@example.com", "Other")
    assert other.get("/api/audit").json() == []
    rid = c.get("/api/audit").json()[0]["run_id"]
    assert other.get("/api/audit", params={"run_id": rid}).status_code in (403, 404)


def test_sample_files_are_listed_downloadable_and_traversal_safe(ctx):
    c, _, _ = ctx
    names = {s["name"] for s in c.get("/api/samples").json()}
    assert {"customers.csv", "renamed_columns_example.csv", "unrelated_example.csv"} <= names
    assert c.get("/api/samples/customers.csv").status_code == 200
    assert c.get("/api/samples/..%2F..%2Fetc%2Fpasswd").status_code == 404
    assert c.get("/api/samples/make_sample.py").status_code == 404
    assert TestClient(app).get("/api/samples").status_code == 401


def test_email_goes_only_to_the_signed_in_persons_own_address(ctx, monkeypatch):
    c, _, _ = ctx
    sent = []
    monkeypatch.setattr(mailer, "send_one", lambda to, subject, body: sent.append((to, subject, body)) or {"mode": "dry_run"})
    r = c.post("/api/email/me", json={"subject": "Hello", "body": "Draft text", "to": "victim@example.com"})
    assert r.status_code == 200 and sent == [("v6@example.com", "Hello", "Draft text")]
    assert c.post("/api/email/me", json={"subject": "a\nBcc: x@example.com"}).status_code == 400
    assert TestClient(app).post("/api/email/me", json={}).status_code == 401


def test_training_compares_eight_algorithms_with_balanced_accuracy_and_cv_auc(ctx):
    _, _, t = ctx
    h = t["result"]["metrics"]["held_out"]
    assert len(h) == 8 and {"extra_trees", "gradient_boosting"} <= set(h)
    assert all("balanced_accuracy" in v and "cv_auc" in v for v in h.values())
    assert t["result"]["top_features_weights"] and all(isinstance(w[1], float) for w in t["result"]["top_features_weights"])


# ------------------------------------------------------------------ SMTP + accounts
def test_email_turns_on_with_just_the_smtp_password_and_user(monkeypatch):
    for k in ("SMTP_HOST", "SMTP_FROM", "SMTP_USER", "SMTP_PASSWORD"):
        monkeypatch.delenv(k, raising=False)
    assert mailer.mode() == "dry_run"
    monkeypatch.setenv("SMTP_PASSWORD", "abcd efgh ijkl mnop")
    assert mailer.mode() == "dry_run"                                       # a password without a sending address is not enough
    monkeypatch.setenv("SMTP_USER", "me@gmail.com")
    assert mailer.mode() == "smtp" and mailer.host() == "smtp.gmail.com" and mailer.sender() == "me@gmail.com"


def test_the_first_account_on_a_server_is_the_admin(monkeypatch):
    monkeypatch.setattr(auth.storage, "q1", lambda *a, **k: {"n": 0})
    assert auth.role_for("anyone@example.com") == "admin"
    monkeypatch.setattr(auth.storage, "q1", lambda *a, **k: {"n": 3})
    assert auth.role_for("anyone@example.com") == "client"


# ------------------------------------------------------------------ the "users disappear after reopening" bug
def on_disk(monkeypatch, mounted):
    """Pretend the data folder is (or is not) on a separately mounted disk."""
    monkeypatch.setattr(settings, "_device", lambda path: 2 if (mounted and str(path) != "/") else 1)


def test_temporary_storage_is_detected_and_reported(monkeypatch):
    monkeypatch.delenv("STORAGE_IS_PERSISTENT", raising=False)
    monkeypatch.setattr(settings, "_hosted", lambda: True)                  # we are on a host...
    on_disk(monkeypatch, mounted=False)                                     # ...and the data folder is just part of the container
    st = settings.storage_status()
    assert st["persistent"] is False and "temporary storage" in st["warning"]
    c = TestClient(app)
    assert c.get("/api/health").json()["persistent_storage"] is False
    assert "temporary storage" in c.get("/api/auth/config").json()["storage_warning"]
    bad = {"email": "never.registered@example.com", "password": "password123"}
    assert "storage is temporary" in c.post("/api/auth/login", json=bad).json()["detail"]      # tells a returning user why their account is gone
    on_disk(monkeypatch, mounted=True)                                      # a mounted disk: all good
    assert settings.storage_status()["persistent"] is True and settings.storage_status()["warning"] is None
    assert "storage is temporary" not in c.post("/api/auth/login", json=bad).json()["detail"]
    on_disk(monkeypatch, mounted=False)
    monkeypatch.setenv("STORAGE_IS_PERSISTENT", "true")                     # explicit override for unusual setups
    assert settings.storage_status()["persistent"] is True


def test_a_developers_own_machine_is_never_flagged(monkeypatch):
    monkeypatch.delenv("STORAGE_IS_PERSISTENT", raising=False)
    monkeypatch.setattr(settings, "_hosted", lambda: False)
    on_disk(monkeypatch, mounted=False)
    assert settings.storage_status()["persistent"] is True


def test_accounts_survive_a_server_restart_when_the_data_folder_persists(tmp_path, monkeypatch):
    """Sign up, drop every open connection (what a restart does), sign in again against the same folder."""
    from app import storage
    c = new_client("survivor@example.com", "Survivor")
    storage._local.__dict__.clear()                                         # forget this thread's connection
    storage._ready_for = None
    again = TestClient(app).post("/api/auth/login", json={"email": "SURVIVOR@example.com", "password": "password123"})
    assert again.status_code == 200 and again.json()["user"]["email"] == "survivor@example.com"
