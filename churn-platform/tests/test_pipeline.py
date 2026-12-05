"""Training, prediction and offers are separate steps; each works on its own."""
import io

import pandas as pd
import pytest

from conftest import SAMPLES, client, offers, predict, train, upload  # noqa: F401
from app import storage

SIX = {"random_forest", "logistic_regression", "naive_bayes", "svm", "ensemble_voting", "ensemble_stacking"}


def test_predict_requires_a_trained_model(client):
    ds = upload(client, "customers.csv")
    saved = [m["id"] for m in storage.q("SELECT id FROM models WHERE active=1")]
    storage.run_sql("UPDATE models SET active=0")
    r = client.post("/api/predict", json={"dataset_id": ds["id"]})
    assert r.status_code == 400 and "Train your own model first" in r.json()["detail"]
    for mid in saved:
        storage.run_sql("UPDATE models SET active=1 WHERE id=?", (mid,))


def test_rule_based_model_never_replaces_an_active_trained_model(client, trained):
    _, run = trained
    client.post(f"/api/models/{run['result']['model_id']}/activate")
    ds = upload(client, "customers_no_labels.csv")
    t = train(client, ds["id"])
    assert t["result"]["mode"] == "rule_based_fallback" and t["result"]["activated"] is False
    assert [m["id"] for m in client.get("/api/models").json() if m["active"]] == [run["result"]["model_id"]]


def test_training_only_creates_a_model(client, trained):
    _, run = trained
    res = run["result"]
    assert res["mode"] == "trained_model" and SIX <= set(res["metrics"]["held_out"])
    assert [s["agent"] for s in run["steps"]] and all(s["status"] == "done" for s in run["steps"])
    assert not storage.q("SELECT 1 FROM assessments WHERE run_id=?", (run["id"],))  # training scored nobody
    assert any(m["id"] == res["model_id"] for m in client.get("/api/models").json())


def test_prediction_uses_saved_model_and_has_alerts_and_drift(client, predicted):
    _, pr = predicted
    d = pr["result"]["dashboard"]
    assert d["customers_scored"] == 1000 and d["high"] + d["medium"] + d["low"] == 1000
    assert pr["result"]["alerts"]["drift"]["status"] in ("stable", "DRIFT DETECTED")
    assert not storage.q("SELECT 1 FROM offers WHERE run_id=?", (pr["id"],))        # prediction made no offers
    rows = client.get(f"/api/predictions/{pr['id']}/customers?level=High").json()
    assert rows["total"] == d["high"] and all(r["risk_level"] == "High" for r in rows["items"])
    assert "email" not in str(rows["items"][0]).lower()


@pytest.mark.parametrize("f,dom", [("spotify_users.csv", "music_streaming"), ("netflix_users.csv", "video_streaming"), ("amazon_customers.csv", "e_commerce")])
def test_other_domains_train_and_predict(client, f, dom):
    ds = upload(client, f)
    t = train(client, ds["id"])
    assert t["state"] == "Completed", t
    assert t["result"]["domain"] == dom
    p = predict(client, ds["id"], t["result"]["model_id"])
    assert p["state"] == "Completed" and p["result"]["dashboard"]["customers_scored"] == 1000


def test_cold_start_creates_rule_based_model_and_still_predicts(client):
    ds = upload(client, "customers_no_labels.csv")
    t = train(client, ds["id"])
    assert t["state"] == "Completed" and t["result"]["mode"] == "rule_based_fallback"
    p = predict(client, ds["id"], t["result"]["model_id"])
    assert p["state"] == "Completed"
    assert p["result"]["dashboard"]["model"]["mode"] == "rule_based_fallback"


def test_predict_on_a_different_file_shape(client, trained):
    """Different column order, a missing column and an unseen plan must not break scoring (schema variability)."""
    ds, run = trained
    df = pd.read_csv(SAMPLES / "customers.csv").sample(frac=1, random_state=1).head(60)
    df = df.drop(columns=["support_contacts", "churn"])[list(reversed([c for c in df.columns if c not in ("support_contacts", "churn")]))]
    df.columns = [c.upper() for c in df.columns]
    df.loc[df.index[:3], "PLAN"] = "Galaxy"
    buf = io.BytesIO(df.to_csv(index=False).encode())
    d2 = client.post("/api/datasets", files={"file": ("shifted.csv", buf, "text/csv")}).json()
    p = predict(client, d2["id"], run["result"]["model_id"], allow_partial=True)   # a column is missing: caller must accept it
    assert p["state"] == "Completed", p
    assert p["result"]["dashboard"]["customers_scored"] == 60
    assert any("missing from this file" in x for x in p["result"]["dashboard"]["quality"]["log"])


def test_predict_on_unrelated_file_fails_clearly(client, trained):
    _, run = trained
    d2 = client.post("/api/datasets", files={"file": ("x.csv", io.BytesIO(b"foo,bar\n1,2\n3,4\n5,6\n7,8\n9,10\n"), "text/csv")}).json()
    r = client.post("/api/predict", json={"dataset_id": d2["id"], "model_id": run["result"]["model_id"]})
    assert r.status_code == 400 and "model columns were found" in r.json()["detail"]


def test_bad_training_data_fails_with_reason(client):
    d = client.post("/api/datasets", files={"file": ("x.csv", io.BytesIO(b"a,b\n1,2\n"), "text/csv")}).json()
    assert train(client, d["id"])["state"] == "Failed"


def test_offers_are_a_separate_step(client, predicted):
    _, pr = predicted
    o = offers(client, pr["id"])
    assert o["state"] == "Completed" and o["result"]["offers"] > 0
    lst = client.get(f"/api/predictions/{pr['id']}/offers").json()
    assert set(lst["summary"]) == {"Pending"}
    assert all(i["level"] in ("High", "Medium") for i in lst["items"])


def test_cancel_before_start_is_respected(client, trained):
    from app import workflows
    ds, _ = trained
    owner = storage.get_user_by_email("tester@example.com")["id"]
    run = storage.create_run("train", owner, dataset_id=ds["id"])
    client.post(f"/api/runs/{run['id']}/cancel")
    workflows.run_training(run["id"])
    assert storage.get_run(run["id"])["state"] == "Cancelled"


def test_config_validation(client):
    assert client.post("/api/config", json={"high_threshold": 0.2, "medium_threshold": 0.5}).status_code == 400
    assert client.post("/api/config", json={"high_threshold": "abc"}).status_code == 400
    ok = client.post("/api/config", json={"high_threshold": 0.7, "medium_threshold": 0.4, "alert_threshold": 0.7})
    assert ok.status_code == 200 and ok.json()["high_threshold"] == 0.7
    client.post("/api/config", json={"high_threshold": 0.6, "medium_threshold": 0.35, "alert_threshold": 0.6})


def test_upload_validation(client):
    assert client.post("/api/datasets", files={"file": ("a.txt", b"x", "text/plain")}).status_code == 400
    assert client.get("/api/runs/nope").status_code == 404


def test_export_blocks_csv_injection(client, predicted):
    _, pr = predicted
    storage.run_sql("UPDATE assessments SET customer_id='=cmd()' WHERE run_id=? AND customer_id=(SELECT customer_id FROM assessments WHERE run_id=? LIMIT 1)", (pr["id"], pr["id"]))
    assert "'=cmd()" in client.get(f"/api/predictions/{pr['id']}/export.csv").text
