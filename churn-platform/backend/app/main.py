"""FastAPI app: datasets -> train -> predict (or general-AI predict) -> customers + email drafts."""
from __future__ import annotations

import csv
import io
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Optional

import pandas as pd
from fastapi import BackgroundTasks, Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import analyst, auth, connectors, crm, features, llm, mailer, storage, workflows
import logging
from .explain import explain
from .settings import storage_status
from .errors import EmailError, TransientError, ValidationError
from .features import EMAIL_RE, detect_roles
from .settings import MAX_UPLOAD_MB, data_dir, env, env_bool, env_int
from .storage import now

app = FastAPI(title="Agentic Churn Platform", version="2.0")
STATIC = Path(__file__).parent / "static"
if env("CORS_ORIGINS"):
    app.add_middleware(CORSMiddleware, allow_origins=[o.strip() for o in env("CORS_ORIGINS").split(",")],
                       allow_methods=["*"], allow_headers=["*"])


def current_user(authorization: str = Header(default=None)) -> dict:
    """Every data endpoint needs a signed-in user (Authorization: Bearer <token>)."""
    u = auth.user_from_header(authorization)
    if not u:
        raise HTTPException(401, "Sign in required")
    if u.get("disabled"):
        raise HTTPException(403, "This account has been disabled. Contact the administrator.")
    return u


U = Depends(current_user)


def admin_user(u: dict = Depends(current_user)) -> dict:
    """Role-based access: administrators manage accounts but can never read another client's data."""
    if u.get("role") != "admin":
        raise HTTPException(403, "Administrator access required")
    return u


def own_run(rid: str, u: dict, kind: str = None) -> dict:
    r = storage.get_run(rid, owner=u["id"])          # 404 (not 403) so other users' ids are not revealed
    if not r or (kind and r["kind"] != kind):
        raise HTTPException(404, "Not found")
    return r


def own_dataset(did: str, u: dict) -> dict:
    d = storage.q1("SELECT * FROM datasets WHERE id=? AND owner=?", (did, u["id"]))
    if not d:
        raise HTTPException(404, "Dataset not found")
    return d


def own_model(mid: str, u: dict) -> dict:
    m = storage.q1("SELECT * FROM models WHERE id=? AND owner=?", (mid, u["id"]))
    if not m:
        raise HTTPException(404, "Model not found")
    return m


def mask(email: str) -> str:
    if not email or "@" not in email:
        return ""
    u, d = email.split("@", 1)
    return (u[:1] + "***@" + d)


def csv_safe(v):
    s = "" if v is None else str(v)
    return "'" + s if s[:1] in "=+-@\t\r" else s


def pred_or_404(pid: str, u: dict) -> dict:
    return own_run(pid, u, "predict")


def run_view(r: dict, full: bool = True) -> dict:
    out = {k: r[k] for k in ("id", "kind", "state", "reason", "created", "finished", "dataset_id", "model_id", "parent_id", "steps")}
    if full:
        out["result"] = r["result"]
    else:
        out["result"] = {k: v for k, v in (r["result"] or {}).items() if k not in ("dashboard", "alerts", "metrics")}
    return out


_st = storage_status()
if _st["warning"]:
    logging.getLogger("uvicorn.error").warning("TEMPORARY STORAGE: %s (data folder: %s)", _st["warning"], _st["path"])


# ------------------------------------------------------------------ health
@app.get("/api/health")
def health():
    st = storage_status()
    return {"ok": True, "workflow_engine": "LangGraph", "login_required": True, "version": "6.0",
            "persistent_storage": st["persistent"], "storage_warning": st["warning"]}


# ------------------------------------------------------------ accounts
class SignupReq(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(max_length=200)
    name: str = Field(default="", max_length=80)


class LoginReq(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(max_length=200)


def _auth_call(fn, *a):
    try:
        return fn(*a)
    except auth.AuthError as e:
        raise HTTPException(e.status, str(e))


@app.get("/api/auth/config")
def auth_config():
    return {"storage_warning": storage_status()["warning"], "email_codes": auth.mail_on(), "signup_open": env("ALLOW_SIGNUP", "true").lower() in {"1", "true", "yes", "on"}}


@app.post("/api/auth/signup")
def signup(body: SignupReq):
    return _auth_call(auth.signup, body.email, body.password, body.name)


@app.post("/api/auth/login")
def login(body: LoginReq):
    return _auth_call(auth.login, body.email, body.password)


class CodeReq(BaseModel):
    email: str = Field(max_length=254)
    purpose: str = Field(default="reset", max_length=10)


class CodeCheck(BaseModel):
    email: str = Field(max_length=254)
    code: str = Field(max_length=12)
    name: str = Field(default="", max_length=80)


class ResetReq(BaseModel):
    email: str = Field(max_length=254)
    code: str = Field(max_length=12)
    password: str = Field(max_length=200)


@app.post("/api/auth/code")
def auth_code(body: CodeReq):
    return _auth_call(auth.request_code, body.email, body.purpose)


@app.post("/api/auth/verify")
def auth_verify(body: CodeCheck):
    return _auth_call(auth.verify_email, body.email, body.code)


@app.post("/api/auth/reset")
def auth_reset(body: ResetReq):
    return _auth_call(auth.reset_password, body.email, body.code, body.password)


@app.get("/api/auth/me")
def me(u: dict = U):
    return auth.public(u)


# ------------------------------------------------------------ administration
@app.get("/api/admin/users")
def admin_users(u: dict = Depends(admin_user)):
    return [{**x, "disabled": bool(x["disabled"])} for x in storage.list_users()]


@app.post("/api/admin/users/{uid}/{action}")
def admin_user_action(uid: str, action: str, u: dict = Depends(admin_user)):
    if action not in ("disable", "enable"):
        raise HTTPException(404, "Not found")
    if uid == u["id"]:
        raise HTTPException(400, "You cannot disable your own account.")
    if not storage.get_user(uid):
        raise HTTPException(404, "User not found")
    storage.run_sql("UPDATE users SET disabled=? WHERE id=?", (1 if action == "disable" else 0, uid))
    return {"id": uid, "disabled": action == "disable"}


# ------------------------------------------------------- CRM connection (FR-05)
class CrmReq(BaseModel):
    url: str = Field(max_length=2000)
    secret: str = Field(default="", max_length=200)


class CrmPushReq(BaseModel):
    min_level: str = "Medium"


@app.get("/api/crm")
def crm_get(u: dict = U):
    return crm.public_connection(u["id"])


@app.put("/api/crm")
def crm_put(body: CrmReq, u: dict = U):
    try:
        return crm.save_connection(u["id"], body.url, body.secret)
    except crm.CrmError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/crm")
def crm_delete(u: dict = U):
    crm.delete_connection(u["id"])
    return {"configured": False}


@app.post("/api/crm/test")
def crm_test(u: dict = U):
    try:
        return crm.test_connection(u["id"])
    except crm.CrmError as e:
        raise HTTPException(400, str(e))


@app.post("/api/predictions/{pid}/crm/push")
def crm_push(pid: str, body: CrmPushReq, bg: BackgroundTasks, u: dict = U):
    pred_or_404(pid, u)
    if not crm.get_connection(u["id"]):
        raise HTTPException(400, "Connect a CRM first (Settings, CRM connection).")
    if body.min_level not in crm.LEVELS:
        raise HTTPException(400, "min_level must be Low, Medium or High.")
    push_id = storage.new_id("crm")
    storage.run_sql("INSERT INTO crm_pushes(id,run_id,owner,status,attempts,records,detail,created) VALUES(?,?,?,?,?,?,?,?)", (push_id, pid, u["id"], "Running", 0, 0, "", now()))
    bg.add_task(crm.push_prediction, pid, u["id"], body.min_level, push_id)
    return {"id": push_id, "status": "Running"}


@app.get("/api/predictions/{pid}/crm")
def crm_pushes(pid: str, u: dict = U):
    pred_or_404(pid, u)
    return storage.q("SELECT id,status,attempts,records,detail,created,finished FROM crm_pushes WHERE run_id=? AND owner=? ORDER BY created DESC, rowid DESC LIMIT 20", (pid, u["id"]))


@app.delete("/api/auth/account")
def delete_account(u: dict = U):
    storage.delete_user_data(u["id"])
    return {"deleted": True}


@app.get("/api/ai/status")
def ai_status(u: dict = U):
    st = llm.status()
    return {"configured": st["configured"], "provider": st["provider"], "model": st["model"], "email": mailer.mode(), "email_from": mailer.sender() or None}


# ------------------------------------------------------------- audit log
@app.get("/api/audit")
def audit_log(run_id: Optional[str] = None, limit: int = 300, u: dict = U):
    """Everything the system did in this account, in plain language (newest first)."""
    if run_id:
        runs = [own_run(run_id, u)]
    else:
        runs = [storage.get_run(r["id"], u["id"]) for r in storage.q("SELECT id FROM runs WHERE owner=? ORDER BY created DESC LIMIT 60", (u["id"],))]
    out = [explain(r, ev) for r in runs if r for ev in r["audit"]]
    out.sort(key=lambda e: e["ts"] or "", reverse=True)
    return out[:max(1, min(limit, 1000))]


# ------------------------------------------------------------- sample files
SAMPLES = Path(env("SAMPLES_DIR") or Path(__file__).resolve().parents[2] / "sample_data")
SAMPLE_INFO = {
    "customers.csv": ("Training", "Telecom/SaaS customers with a churn column"),
    "customers_no_labels.csv": ("Predict", "The same customers without the churn column"),
    "spotify_users.csv": ("Training", "Music streaming users with a churn column"),
    "netflix_users.csv": ("Training", "Video streaming users with a churn column"),
    "amazon_customers.csv": ("Training", "E-commerce customers with a churn column"),
    "renamed_columns_example.csv": ("Predict", "Same data, different column names: the general AI can match them"),
    "unrelated_example.csv": ("Predict", "A different kind of file: the schema check will stop and offer the general AI"),
}


@app.get("/api/samples")
def samples(u: dict = U):
    if not SAMPLES.exists():
        return []
    return [{"name": p.name, "use": SAMPLE_INFO.get(p.name, ("", ""))[0], "about": SAMPLE_INFO.get(p.name, ("", ""))[1]}
            for p in sorted(SAMPLES.glob("*.csv")) if p.name in SAMPLE_INFO]


@app.get("/api/samples/{name}")
def sample(name: str, u: dict = U):
    p = SAMPLES / name
    if "/" in name or "\\" in name or name not in SAMPLE_INFO or not p.is_file():
        raise HTTPException(404, "No such sample")
    return FileResponse(p, media_type="text/csv", filename=name)


# ------------------------------------------------- email a draft to yourself
class SelfMail(BaseModel):
    subject: str = Field(default="Test email from Churn Platform", max_length=120)
    body: str = Field(default="", max_length=2000)


@app.post("/api/email/me")
def email_me(body: SelfMail, u: dict = U):
    """Sends to the signed-in account's own address only. Customers are never emailed by this app."""
    if re.search(r"[\r\n]", body.subject):
        raise HTTPException(400, "Subject must be one line")
    text = body.body or "This is a test email. If you can read it, your email settings work."
    try:
        r = mailer.send_one(u["email"], body.subject, text)
    except (TransientError, EmailError) as e:
        raise HTTPException(502, f"The email could not be sent: {e}")
    return {"sent": True, "to": u["email"], "mode": r["mode"]}


@app.get("/api/config")
def get_cfg(u: dict = U):
    return storage.get_config(u["id"])


@app.post("/api/config")
def set_cfg(cfg: dict, u: dict = U):
    try:
        return storage.set_config(u["id"], cfg)
    except ValueError as e:
        raise HTTPException(400, str(e))


# ---------------------------------------------------------------- datasets
async def read_limited(file: UploadFile) -> bytes:
    buf, size = bytearray(), 0
    while chunk := await file.read(1024 * 1024):
        size += len(chunk)
        if size > MAX_UPLOAD_MB * 1024 * 1024:
            raise HTTPException(413, f"File is larger than {MAX_UPLOAD_MB} MB")
        buf += chunk
    return bytes(buf)


def register_dataset(df: pd.DataFrame, name: str, source: str, owner: str, purpose: str = "train") -> dict:
    df.columns = [str(c).strip() for c in df.columns]
    if df.shape[0] < 1 or df.shape[1] < 2:
        raise HTTPException(400, "The file needs at least one row and two columns")
    did = storage.new_id("ds")
    path = data_dir() / "datasets" / owner
    path.mkdir(parents=True, exist_ok=True)
    fp = path / f"{did}.csv"
    df.to_csv(fp, index=False)
    roles = detect_roles(df)
    prof = {"roles": {c: r for c, r in roles.items() if r != "feature"},
            "has_labels": "label" in roles.values(), "has_email": "email" in roles.values(), "has_consent": "consent" in roles.values(),
            "missing_cells": int(df.isna().sum().sum())}
    storage.run_sql("INSERT INTO datasets(id,name,source,created,rows,columns,profile,path,owner,purpose) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (did, name, source, now(), len(df), storage.J(list(df.columns)), storage.J(prof), str(fp), owner, purpose))
    return dataset_view(storage.q1("SELECT * FROM datasets WHERE id=?", (did,)))


def dataset_view(d: dict) -> dict:
    return {"id": d["id"], "name": d["name"], "source": d["source"], "created": d["created"], "rows": d["rows"],
            "columns": storage.L(d["columns"], []), "profile": storage.L(d["profile"], {}), "purpose": d.get("purpose") or "train"}


@app.post("/api/datasets")
async def upload_dataset(file: UploadFile = File(...), purpose: str = Form("train"), u: dict = U):
    if purpose not in ("train", "test"):
        raise HTTPException(400, "purpose must be train or test")
    if not (file.filename or "").lower().endswith(".csv"):
        raise HTTPException(400, "Please upload a .csv file")
    raw = await read_limited(file)
    try:
        df = pd.read_csv(io.BytesIO(raw), encoding_errors="replace")
    except Exception as e:
        raise HTTPException(400, f"Cannot parse CSV: {e}")
    return register_dataset(df, Path(file.filename).name, "csv", u["id"], purpose)


class StripeReq(BaseModel):
    api_key: Optional[str] = None
    max_rows: int = Field(default=5000, ge=1, le=50000)


@app.post("/api/datasets/stripe")
def import_stripe(body: StripeReq, u: dict = U):
    try:
        df = connectors.fetch_stripe(body.api_key or env("STRIPE_API_KEY"), body.max_rows)
    except ValidationError as e:
        raise HTTPException(400, str(e))
    except TransientError as e:
        raise HTTPException(503, str(e))
    return register_dataset(df, "stripe_subscriptions", "stripe", u["id"], "train")


@app.get("/api/datasets")
def list_datasets(u: dict = U):
    return [dataset_view(d) for d in storage.q("SELECT * FROM datasets WHERE owner=? ORDER BY created DESC", (u["id"],))]


@app.get("/api/datasets/{did}/preview")
def preview(did: str, u: dict = U):
    d = own_dataset(did, u)
    df = pd.read_csv(d["path"], nrows=5)
    roles = detect_roles(df)
    for c, r in roles.items():
        if r == "email":
            df[c] = df[c].map(lambda v: mask(str(v)))
        elif r in ("phone", "name"):
            df[c] = "•••"
    return {"columns": list(df.columns), "rows": df.astype(object).where(df.notna(), None).values.tolist()}


# ------------------------------------------------------------------- train
class TrainReq(BaseModel):
    dataset_id: str


@app.post("/api/train")
def train(body: TrainReq, bg: BackgroundTasks, u: dict = U):
    own_dataset(body.dataset_id, u)
    run = storage.create_run("train", u["id"], dataset_id=body.dataset_id)
    bg.add_task(workflows.run_training, run["id"])
    return {"run_id": run["id"]}


@app.get("/api/models")
def list_models(u: dict = U):
    out = []
    for m in storage.q("SELECT * FROM models WHERE owner=? ORDER BY created DESC", (u["id"],)):
        out.append({"id": m["id"], "name": m["name"], "created": m["created"], "dataset_id": m["dataset_id"], "mode": m["mode"],
                    "active": bool(m["active"]), "metrics": storage.L(m["metrics"], {}), "summary": storage.L(m["summary"], {})})
    return out


@app.post("/api/models/{mid}/activate")
def activate_model(mid: str, u: dict = U):
    own_model(mid, u)
    with storage.tx() as c:
        c.execute("UPDATE models SET active=0 WHERE owner=?", (u["id"],))
        c.execute("UPDATE models SET active=1 WHERE id=? AND owner=?", (mid, u["id"]))
    return {"active": mid}


@app.get("/api/models/{mid}/check/{did}")
def check_test_file(mid: str, did: str, u: dict = U):
    """Is this (test) file compatible with the schema the model was trained on?"""
    m, d = own_model(mid, u), own_dataset(did, u)
    try:
        spec = workflows.load_bundle(m["id"])["spec"]
        df = pd.read_csv(d["path"])
    except Exception as e:
        raise HTTPException(400, f"Could not read the model or file: {type(e).__name__}")
    return {**features.schema_check(spec, df), "model_id": mid, "dataset_id": did}


# ----------------------------------------------------------------- predict
class PredictReq(BaseModel):
    dataset_id: str
    model_id: Optional[str] = None
    allow_partial: bool = False          # accept a file that lacks some model columns


@app.post("/api/predict")
def predict(body: PredictReq, bg: BackgroundTasks, u: dict = U):
    d = own_dataset(body.dataset_id, u)
    m = own_model(body.model_id, u) if body.model_id else storage.q1("SELECT * FROM models WHERE active=1 AND owner=?", (u["id"],))
    if not m:
        raise HTTPException(400, "Train your own model first (Train tab), then run a prediction.")
    try:
        chk = features.schema_check(workflows.load_bundle(m["id"])["spec"], pd.read_csv(d["path"]))
    except Exception as e:
        raise HTTPException(400, f"Could not read the model or file: {type(e).__name__}")
    if chk["status"] == "mismatch" or (chk["status"] == "partial" and not body.allow_partial):
        raise HTTPException(400, "Schema differs from the training file. " + chk["message"] + (f" Missing: {', '.join(chk['missing'][:8])}." if chk["missing"] else ""))
    run = storage.create_run("predict", u["id"], dataset_id=body.dataset_id, model_id=m["id"])
    bg.add_task(workflows.run_prediction, run["id"])
    return {"run_id": run["id"]}


@app.post("/api/predict/general")
def predict_general(body: PredictReq, bg: BackgroundTasks, u: dict = U):
    """Continue with the general AI after the schema check failed: map the columns (Groq), or score the file on its own columns."""
    d = own_dataset(body.dataset_id, u)
    m = own_model(body.model_id, u) if body.model_id else storage.q1("SELECT * FROM models WHERE active=1 AND owner=?", (u["id"],))
    if not m:
        raise HTTPException(400, "Train your own model first (Train page), then run a prediction.")
    run = storage.create_run("predict", u["id"], dataset_id=d["id"], model_id=m["id"])
    bg.add_task(workflows.run_prediction, run["id"], True)
    return {"run_id": run["id"]}


@app.get("/api/runs")
def list_runs(kind: Optional[str] = None, u: dict = U):
    rows = storage.q("SELECT id FROM runs WHERE owner=? " + ("AND kind=? " if kind else "") + "ORDER BY created DESC LIMIT 100", (u["id"], kind) if kind else (u["id"],))
    return [run_view(storage.get_run(r["id"], u["id"]), full=False) for r in rows]


@app.get("/api/runs/{rid}")
def get_run(rid: str, u: dict = U):
    return run_view(own_run(rid, u))


@app.post("/api/runs/{rid}/cancel")
def cancel_run(rid: str, u: dict = U):
    r = own_run(rid, u)
    if r["state"] in ("Queued", "Running"):
        storage.update_run(rid, state="Cancelled", reason="Cancelled by user", finished=now())
        storage.audit(rid, "cancelled")
    return {"state": storage.get_run(rid, u["id"])["state"]}


@app.get("/api/runs/{rid}/audit")
def run_audit(rid: str, u: dict = U):
    return own_run(rid, u)["audit"]


# ------------------------------------------------------------- predictions
@app.get("/api/predictions/{pid}/customers")
def customers(pid: str, level: Optional[str] = None, q: Optional[str] = None, limit: int = 100, offset: int = 0, u: dict = U):
    pred_or_404(pid, u)
    where, args = ["a.run_id=?"], [pid]
    if level:
        where.append("a.level=?"); args.append(level.capitalize())
    if q and q.strip():
        where.append("(a.customer_id LIKE ? ESCAPE '\\' OR COALESCE(c.name,'') LIKE ? ESCAPE '\\' OR COALESCE(c.email,'') LIKE ? ESCAPE '\\')"); args += [_like(q)] * 3
    limit = max(1, min(limit, 500))
    join = "LEFT JOIN contacts c ON c.run_id=a.run_id AND c.customer_id=a.customer_id"
    rows = storage.q(f"SELECT a.*, o.offer_type, o.status ostatus FROM assessments a LEFT JOIN offers o ON o.run_id=a.run_id AND o.customer_id=a.customer_id {join} "
                     f"WHERE {' AND '.join(where)} ORDER BY a.score DESC LIMIT ? OFFSET ?", (*args, limit, offset))
    total = storage.q1(f"SELECT COUNT(*) n FROM assessments a {join} WHERE {' AND '.join(where)}", args)["n"]
    return {"total": total, "items": [{"customer_id": r["customer_id"], "plan": r["plan"], "churn_score": r["score"], "risk_level": r["level"],
                                       "top_factors": storage.L(r["factors"], []), "monthly_charges": r["revenue"], "clv_band": r["clv_band"],
                                       "offer_type": r["offer_type"], "offer_status": r["ostatus"]} for r in rows]}


@app.get("/api/predictions/{pid}/customers/{cid}")
def customer_detail(pid: str, cid: str, u: dict = U):
    pred_or_404(pid, u)
    a = storage.q1("SELECT * FROM assessments WHERE run_id=? AND customer_id=?", (pid, cid))
    if not a:
        raise HTTPException(404, "Customer not found")
    o = storage.q1("SELECT * FROM offers WHERE run_id=? AND customer_id=?", (pid, cid))
    c = storage.q1("SELECT email FROM contacts WHERE run_id=? AND customer_id=?", (pid, cid))
    d = storage.q1("SELECT status, ts, detail FROM deliveries WHERE run_id=? AND customer_id=?", (pid, cid))
    return {"customer_id": cid, "plan": a["plan"], "churn_score": a["score"], "risk_level": a["level"], "clv_band": a["clv_band"],
            "top_factors": storage.L(a["factors"], []), "offer": o, "email_on_file": mask(c["email"]) if c else "", "delivery": d}


@app.post("/api/predictions/{pid}/analyst")
def ask_analyst(pid: str, body: dict, u: dict = U):
    q = str(body.get("question", "")).strip()
    if not q:
        raise HTTPException(400, "Ask a question")
    pred_or_404(pid, u)
    try:
        return analyst.ask(pid, q)
    except ValidationError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(502, f"The analyst could not reach Groq: {type(e).__name__}")


# ------------------------------------------------------------------ offers
@app.post("/api/predictions/{pid}/offers/generate")
def generate_offers(pid: str, bg: BackgroundTasks, u: dict = U):
    p = pred_or_404(pid, u)
    if p["state"] != "Completed":
        raise HTTPException(400, "Wait for the prediction to finish")
    run = storage.create_run("offers", u["id"], parent_id=pid, dataset_id=p["dataset_id"], model_id=p["model_id"])
    bg.add_task(workflows.run_offers, run["id"])
    return {"run_id": run["id"]}


def _like(q: str) -> str:
    return "%" + q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


@app.get("/api/predictions/{pid}/offers")
def list_offers(pid: str, status: Optional[str] = None, q: Optional[str] = None, level: Optional[str] = None, limit: int = 200, offset: int = 0, u: dict = U):
    """Drafted emails, one per customer. `q` searches customer id, name, email, plan, offer and subject."""
    pred_or_404(pid, u)
    where, args = "o.run_id=?", [pid]
    if status:
        where += " AND o.status=?"; args.append(status)
    if level:
        where += " AND a.level=?"; args.append(level.capitalize())
    if q and q.strip():
        cols = ("o.customer_id", "COALESCE(c.name,'')", "COALESCE(c.email,'')", "COALESCE(a.plan,'')", "o.offer_type", "o.subject")
        where += " AND (" + " OR ".join(f"{c} LIKE ? ESCAPE '\\'" for c in cols) + ")"
        args += [_like(q)] * len(cols)
    base = ("FROM offers o JOIN assessments a ON a.run_id=o.run_id AND a.customer_id=o.customer_id "
            f"LEFT JOIN contacts c ON c.run_id=o.run_id AND c.customer_id=o.customer_id WHERE {where}")
    total = storage.q1("SELECT COUNT(*) n " + base, args)["n"]
    rows = storage.q("SELECT o.customer_id, o.offer_type, o.incentive_pct, o.plan_tier, o.cost, o.rationale, o.subject, o.body, o.status, "
                     "a.plan, a.score, a.level, c.email, c.name " + base + " ORDER BY a.score DESC LIMIT ? OFFSET ?", (*args, max(1, min(limit, 500)), offset))
    items = [{**{k: r[k] for k in ("customer_id", "offer_type", "incentive_pct", "plan_tier", "cost", "rationale", "subject", "body", "status", "plan", "score", "level")},
              "name": r["name"] or "", "email": r["email"] or "", "has_email": bool(EMAIL_RE.match(r["email"] or ""))} for r in rows]
    summary = {r["status"]: r["n"] for r in storage.q("SELECT status, COUNT(*) n FROM offers WHERE run_id=? GROUP BY status", (pid,))}
    latest = storage.q1("SELECT id FROM runs WHERE kind='offers' AND parent_id=? ORDER BY created DESC LIMIT 1", (pid,))
    return {"summary": summary, "total": total, "items": items,
            "offers_run": run_view(storage.get_run(latest["id"], u["id"]), full=True) if latest else None}


@app.get("/api/predictions/{pid}/offers/export.csv")
def export_drafts(pid: str, u: dict = U):
    pred_or_404(pid, u)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["customer_id", "name", "email", "risk_level", "offer", "subject", "email_text"])
    for r in storage.q("SELECT o.customer_id, c.name, c.email, a.level, o.offer_type, o.subject, o.body FROM offers o JOIN assessments a ON a.run_id=o.run_id AND a.customer_id=o.customer_id "
                       "LEFT JOIN contacts c ON c.run_id=o.run_id AND c.customer_id=o.customer_id WHERE o.run_id=? AND o.status<>'Rejected' ORDER BY a.score DESC", (pid,)):
        w.writerow([csv_safe(r["customer_id"]), csv_safe(r["name"]), csv_safe(r["email"]), r["level"], csv_safe(r["offer_type"]), csv_safe(r["subject"]), csv_safe(r["body"])])
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv", headers={"Content-Disposition": f"attachment; filename=email_drafts_{pid}.csv"})


class IdList(BaseModel):
    customer_ids: list[str] = []
    all_pending: bool = False
    approver: str = ""


def _targets(pid: str, body: IdList, status: str) -> list[str]:
    if body.all_pending:
        return [r["customer_id"] for r in storage.q("SELECT customer_id FROM offers WHERE run_id=? AND status=?", (pid, status))]
    return body.customer_ids


@app.post("/api/predictions/{pid}/offers/approve")
def approve(pid: str, body: IdList, u: dict = U):
    pred_or_404(pid, u)
    approver = (body.approver or u["name"] or u["email"])[:60]
    n = 0
    for cid in _targets(pid, body, "Pending"):
        with storage.tx() as c:
            cur = c.execute("UPDATE offers SET status='Approved', approval_id=?, approver=? WHERE run_id=? AND customer_id=? AND status IN ('Pending','Skipped','Rejected')",
                            (f"APR-{uuid.uuid4().hex[:6]}", approver, pid, cid))
            n += cur.rowcount
    storage.audit(pid, "offers_approved", count=n, approver=approver, user=u["email"])
    return {"approved": n}


@app.post("/api/predictions/{pid}/offers/reject")
def reject(pid: str, body: IdList, u: dict = U):
    pred_or_404(pid, u)
    n = 0
    for cid in _targets(pid, body, "Pending"):
        with storage.tx() as c:
            n += c.execute("UPDATE offers SET status='Rejected' WHERE run_id=? AND customer_id=? AND status IN ('Pending','Approved')", (pid, cid)).rowcount
    storage.audit(pid, "offers_rejected", count=n)
    return {"rejected": n}


class EditMsg(BaseModel):
    subject: str = Field(max_length=120)
    body: str = Field(max_length=2000)


@app.put("/api/predictions/{pid}/offers/{cid}/message")
def edit_message(pid: str, cid: str, body: EditMsg, u: dict = U):
    pred_or_404(pid, u)
    if re.search(r"[\r\n]", body.subject):
        raise HTTPException(400, "Subject must be one line")
    with storage.tx() as c:
        n = c.execute("UPDATE offers SET subject=?, body=? WHERE run_id=? AND customer_id=? AND status IN ('Pending','Approved','Skipped')",
                      (body.subject, body.body, pid, cid)).rowcount
    if not n:
        raise HTTPException(409, "This message can no longer be edited")
    return {"ok": True}


@app.get("/api/predictions/{pid}/offers/{cid}/message")
def get_message(pid: str, cid: str, u: dict = U):
    pred_or_404(pid, u)
    o = storage.q1("SELECT subject, body, status, offer_type FROM offers WHERE run_id=? AND customer_id=?", (pid, cid))
    if not o:
        raise HTTPException(404, "Offer not found")
    return o


@app.get("/api/predictions/{pid}/export.csv")
def export(pid: str, u: dict = U):
    pred_or_404(pid, u)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["customer_id", "plan", "churn_score", "risk_level", "top_factors", "offer", "offer_status"])
    for r in storage.q("SELECT a.customer_id, a.plan, a.score, a.level, a.factors, o.offer_type, o.status FROM assessments a "
                       "LEFT JOIN offers o ON o.run_id=a.run_id AND o.customer_id=a.customer_id "
                       "WHERE a.run_id=? ORDER BY a.score DESC", (pid,)):
        f = "; ".join(f"{x['direction']} {x['feature']}" for x in storage.L(r["factors"], []))
        w.writerow([csv_safe(r["customer_id"]), csv_safe(r["plan"]), r["score"], r["level"], csv_safe(f), csv_safe(r["offer_type"]), r["status"] or ""])
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv", headers={"Content-Disposition": f"attachment; filename=churn_{pid}.csv"})


# --------------------------------------------------------------- front end
@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/sw.js", include_in_schema=False)
def sw():
    return FileResponse(STATIC / "sw.js", media_type="application/javascript")


@app.get("/manifest.webmanifest", include_in_schema=False)
def manifest():
    return FileResponse(STATIC / "manifest.webmanifest", media_type="application/manifest+json")


app.mount("/static", StaticFiles(directory=STATIC), name="static")


# ----------------------------------------------- scheduled retraining (FR-02)
def _scheduler() -> None:
    interval = env_int("RETRAIN_CHECK_SECONDS", 3600)

    def loop():
        while True:
            time.sleep(interval)
            try:
                workflows.scheduled_retrains()
            except Exception:                       # never let the scheduler thread die
                pass
    threading.Thread(target=loop, daemon=True, name="retrain-scheduler").start()


@app.on_event("startup")
def start_scheduler():
    if not env_bool("DISABLE_SCHEDULER", False):
        _scheduler()
