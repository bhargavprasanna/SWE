import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "backend"))
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="churn-test-")
os.environ["DISABLE_SCHEDULER"] = "1"
for k in ("GROQ_API_KEY", "SMTP_HOST", "SMTP_FROM", "SMTP_USER", "SMTP_PASSWORD", "API_KEY", "ALERT_EMAIL_TO", "STRIPE_API_KEY", "ALLOW_SIGNUP", "ADMIN_EMAILS", "ALLOW_PRIVATE_CRM", "ALLOW_INSECURE_CRM"):
    os.environ.pop(k, None)
os.environ["EMAIL_DELAY_MS"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

from app import llm  # noqa: E402
from app.main import app  # noqa: E402

SAMPLES = ROOT / "sample_data"


TESTER = "tester@example.com"


def new_client(email: str = TESTER, name: str = "Tester") -> TestClient:
    """A client signed in as its own user (each user has private datasets, models and results)."""
    c = TestClient(app)
    r = c.post("/api/auth/signup", json={"email": email, "password": "password123", "name": name})
    if r.status_code == 409:                      # the account already exists in this test session: sign in instead
        r = c.post("/api/auth/login", json={"email": email, "password": "password123"})
    assert r.status_code == 200, r.text
    c.headers.update({"Authorization": "Bearer " + r.json()["token"]})
    return c


@pytest.fixture(scope="session")
def client():
    return new_client()


@pytest.fixture(autouse=True)
def no_llm_by_default():
    llm.set_llm_override(None)
    os.environ.pop("GROQ_API_KEY", None)
    yield
    llm.set_llm_override(None)


def upload(client, name, path=None):
    p = path or SAMPLES / name
    return client.post("/api/datasets", files={"file": (name, open(p, "rb"), "text/csv")}).json()


def train(client, ds_id):
    rid = client.post("/api/train", json={"dataset_id": ds_id}).json()["run_id"]
    return client.get(f"/api/runs/{rid}").json()


def predict(client, ds_id, model_id=None, allow_partial=False):
    body = {"dataset_id": ds_id, "allow_partial": allow_partial, **({"model_id": model_id} if model_id else {})}
    rid = client.post("/api/predict", json=body).json()["run_id"]
    return client.get(f"/api/runs/{rid}").json()


def offers(client, pid):
    rid = client.post(f"/api/predictions/{pid}/offers/generate").json()["run_id"]
    return client.get(f"/api/runs/{rid}").json()


@pytest.fixture(scope="session")
def trained(client):
    ds = upload(client, "customers.csv")
    run = train(client, ds["id"])
    assert run["state"] == "Completed", run
    return ds, run


@pytest.fixture(scope="session")
def predicted(client, trained):
    ds, run = trained
    pr = predict(client, ds["id"], run["result"]["model_id"])
    assert pr["state"] == "Completed", pr
    return ds, pr
