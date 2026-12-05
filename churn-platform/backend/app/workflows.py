"""LangGraph workflows. Training, prediction, offers and sending are four *separate* graphs
run as four separate jobs, so each can be repeated independently.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, TypedDict

import joblib
import numpy as np
import pandas as pd
from langgraph.graph import END, START, StateGraph

from . import agents as A
from . import crm, general_ai, llm, storage
from .errors import TransientError, ValidationError
from .settings import data_dir
from .storage import audit, now, step


class State(TypedDict, total=False):
    ctx: dict
    run_id: str
    halted: str


def build_graph(agent_list: list):
    """Linear LangGraph of agents with retries, live step tracking and cancel support."""
    def make_node(agent):
        def run(state: State) -> dict:
            rid, ctx = state["run_id"], state["ctx"]
            run = storage.get_run(rid)
            if run and run["state"] == "Cancelled":
                return {"halted": "Cancelled by user"}
            step(rid, agent.name, "running")
            retries = int(ctx["cfg"]["max_retries"])
            for attempt in range(retries + 1):
                try:
                    ctx = agent.execute(ctx)
                    agent.validate(ctx)
                    break
                except TransientError as e:
                    audit(rid, f"{agent.name}_retry", attempt=attempt + 1, error=str(e)[:200])
                    if attempt == retries:
                        step(rid, agent.name, "failed", str(e)[:200])
                        raise
                    time.sleep(min(0.4 * 2 ** attempt, 6))
                except Exception as e:
                    step(rid, agent.name, "failed", f"{type(e).__name__}: {e}"[:200])
                    raise
            used_llm = agent.llm_powered and llm.groq_configured()
            step(rid, agent.name, "done", "Groq-assisted" if used_llm else ("local" if agent.llm_powered else ""))
            audit(rid, f"{agent.name}_ok", engine="langgraph", llm="Groq" if used_llm else None)
            return {"ctx": ctx}
        return run

    g = StateGraph(State)
    names = [a.name for a in agent_list]
    for a in agent_list:
        g.add_node(a.name, make_node(a))
    g.add_edge(START, names[0])
    for left, right in zip(names, names[1:]):
        g.add_conditional_edges(left, lambda s: END if s.get("halted") else "next", {END: END, "next": right})
    g.add_edge(names[-1], END)
    return g.compile()


def _run_graph(agent_list, run_id: str, ctx: dict) -> dict:
    owner = storage.get_run(run_id)["owner"]
    ctx["run_id"], ctx["owner"], ctx["cfg"] = run_id, owner, storage.get_config(owner)
    graph = build_graph(agent_list)
    out = graph.invoke({"ctx": ctx, "run_id": run_id})
    if out.get("halted"):
        raise _Halt(out["halted"])
    return out["ctx"]


class _Halt(Exception):
    pass


def _finish(rid: str, fn):
    """Run a job body, mapping outcomes to a final run state."""
    cur = storage.get_run(rid)
    if cur and cur["state"] == "Cancelled":      # cancelled while still queued
        return
    storage.update_run(rid, state="Running")
    try:
        fn()
    except _Halt as e:
        storage.update_run(rid, state="Cancelled", reason=str(e), finished=now())
    except ValidationError as e:
        storage.update_run(rid, state="Failed", reason=str(e), finished=now())
        audit(rid, "failed", reason=str(e))
    except Exception as e:  # noqa: BLE001 - report any failure to the user
        storage.update_run(rid, state="Failed", reason=f"{type(e).__name__}: {e}"[:400], finished=now())
        audit(rid, "failed", reason=f"{type(e).__name__}: {e}"[:400])


def models_dir() -> Path:
    p = data_dir() / "models"
    p.mkdir(exist_ok=True)
    return p


def load_dataset(dataset_id: str) -> pd.DataFrame:
    ds = storage.q1("SELECT * FROM datasets WHERE id=?", (dataset_id,))
    if not ds:
        raise ValidationError("Dataset not found.")
    return pd.read_csv(ds["path"])


def load_bundle(model_id: str) -> dict:
    m = storage.q1("SELECT * FROM models WHERE id=?", (model_id,))
    if not m:
        raise ValidationError("Model not found.")
    return joblib.load(m["path"])


# ---------------------------------------------------------------- 1. TRAIN
def run_training(run_id: str) -> None:
    def body():
        run = storage.get_run(run_id)
        audit(run_id, "training_started", engine="langgraph", dataset=run["dataset_id"])
        raw = load_dataset(run["dataset_id"])
        ctx = _run_graph([A.DataAgent(), A.MLAgent(), A.ModelReviewAgent()], run_id, {"raw": raw, "mode": "fit"})
        b = ctx["bundle"]
        mid = storage.new_id("mod")
        path = models_dir() / f"{mid}.joblib"
        joblib.dump(b, path)
        # The newest validated model becomes active. A rule-based (unvalidated) model never replaces an active one.
        active = storage.q1("SELECT id, mode FROM models WHERE active=1 AND owner=?", (run["owner"],))
        activate = active is None or b["mode"] == "trained_model"
        summary = {"version": b["version"], "n_features": len(b["feature_names"]), "domain": b["spec"]["domain"],
                   "ai_review": b.get("ai_review"), "quality": ctx["quality"], "trained_on_rows": ctx["quality"]["records"],
                   "top_features": [b["feature_names"][i] for i in np.argsort(-b["imp"])[:5]],
                   "top_features_weights": [[b["feature_names"][i], round(float(b["imp"][i]), 4)] for i in np.argsort(-b["imp"])[:6]]}
        storage.run_sql("INSERT INTO models(id,name,created,dataset_id,mode,metrics,summary,path,active,owner) VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (mid, b["version"], now(), run["dataset_id"], b["mode"], storage.J(b["metrics"]), storage.J(summary), str(path), 0, run["owner"]))
        if activate:
            with storage.tx() as c:
                c.execute("UPDATE models SET active=0 WHERE owner=?", (run["owner"],))
                c.execute("UPDATE models SET active=1 WHERE id=?", (mid,))
            audit(run_id, "model_activated", model=mid)
        storage.update_run(run_id, state="Completed", finished=now(), model_id=mid,
                           result={"model_id": mid, "activated": activate, **summary, "metrics": b["metrics"], "mode": b["mode"]})
        audit(run_id, "model_saved", model=mid, mode=b["mode"])
    _finish(run_id, body)


# -------------------------------------------------------------- 2. PREDICT
def _prepare_general(run_id: str, bundle: dict, raw: pd.DataFrame):
    """General-AI fallback for a file that does not match the model. Returns (bundle, frame, info)."""
    from .features import schema_check
    step(run_id, "GeneralAI", "running")
    gm = general_ai.build_mapping(bundle["spec"], raw)
    info = {"requested": True, "ai_used": gm["ai_used"] and llm.groq_configured(), "coverage": gm["coverage"],
            "mapping": [{"model_column": m, "file_column": p["file_column"], "by": p["by"], "confidence": p["confidence"]}
                        for m, p in gm["pairs"].items() if m != p["file_column"]],
            "unmatched": gm["unmatched"]}
    remapped = general_ai.remap(raw, gm["pairs"])
    chk = schema_check(bundle["spec"], remapped)
    if chk["status"] != "mismatch" and gm["coverage"] >= general_ai.MIN_COVERAGE:      # too many guessed-at columns make a trained model's score meaningless
        info["strategy"] = "mapped"
        info["summary"] = (f"{len(info['mapping'])} column(s) of your file were matched to the trained model's columns"
                           + (" with Groq's help" if info["ai_used"] else "") + "; the trained model scored your customers."
                           + (f" {len(gm['unmatched'])} column(s) had no match and used training medians." if gm["unmatched"] else ""))
        step(run_id, "GeneralAI", "done", "columns matched" + (" (Groq)" if info["ai_used"] else ""))
        return bundle, remapped, info
    # too little in common: score the file on its own columns with transparent rules (never trains on it)
    try:
        ctx = _run_graph([A.DataAgent(), A.MLAgent()], run_id, {"raw": general_ai.strip_labels(raw), "mode": "fit"})
    except Exception as e:
        raise ValidationError("The general AI could not find columns in this file that describe customer behaviour "
                              "(for example usage, tenure, payments or support contacts), so it cannot estimate churn. "
                              f"Upload a file of customers with such columns. ({str(e)[:120]})")
    info["strategy"] = "fresh"
    info["summary"] = ("This file does not share enough columns with your trained model, so the general AI scored it on its own "
                       "columns with transparent rules" + (" (Groq interpreted the columns)" if llm.groq_configured() else "")
                       + ". Treat these scores as an estimate: they are not validated against past churn.")
    step(run_id, "GeneralAI", "done", "scored on the file's own columns")
    return ctx["bundle"], raw, info


def run_prediction(run_id: str, general: bool = False) -> None:
    def body():
        t0 = time.perf_counter()
        run = storage.get_run(run_id)
        audit(run_id, "prediction_started", engine="langgraph", model=run["model_id"], general_ai=general)
        bundle = load_bundle(run["model_id"])
        raw = load_dataset(run["dataset_id"])
        gen = None
        if general:
            bundle, raw, gen = _prepare_general(run_id, bundle, raw)
            audit(run_id, "general_ai_used", strategy=gen["strategy"], coverage=gen["coverage"], groq=gen["ai_used"])
        ctx = _run_graph([A.DataAgent(), A.RiskAgent(), A.MonitorAgent(), A.InsightAgent()], run_id,
                         {"raw": raw, "mode": "apply", "bundle": bundle})
        rows = [(run_id, a["customer_id"], a["plan"], a["churn_score"], a["risk_level"], storage.J(a["top_factors"]),
                 a["monthly_charges"], a["clv_band"]) for a in ctx["assessments"]]
        storage.many("INSERT OR REPLACE INTO assessments VALUES(?,?,?,?,?,?,?,?)", rows)
        c = ctx["contacts"]
        storage.many("INSERT OR REPLACE INTO contacts VALUES(?,?,?,?,?,?)",
                     [(run_id, cid, v.get("email", ""), v.get("name", ""), v.get("phone", ""), v.get("consent", "")) for cid, v in c.items()])
        dash = ctx["dashboard"]
        dash["agentic_workflow"] = {"engine": "LangGraph", "agents": ["DataAgent", "RiskAgent", "MonitorAgent", "InsightAgent"],
                                    "llm_provider": "Groq" if llm.groq_configured() else "Not configured (local fallbacks)",
                                    "llm_model": llm.model_name() if llm.groq_configured() else None}
        secs = max(time.perf_counter() - t0, 1e-6)
        perf = {"seconds": round(secs, 2), "customers_per_second": round(len(rows) / secs, 1), "ms_per_customer": round(1000 * secs / max(len(rows), 1), 2)}
        storage.update_run(run_id, state="Completed", finished=now(),
                           result={"dashboard": dash, "alerts": ctx["alerts"], "contact_columns": ctx["quality"]["contact_columns"],
                                   "records": len(rows), "performance": perf, "automation": {}, "general_ai": gen})
        audit(run_id, "scored", customers=len(rows), high=dash["high"], drift=dash["drift"]["status"], seconds=perf["seconds"],
              model=dash["model"]["version"], n=len(rows))
        _automation(run_id, run, ctx)
    _finish(run_id, body)


# ------------------------------------------------- automation (FR-02/04/05)
def _automation(run_id: str, run: dict, ctx: dict) -> None:
    """Runs after a prediction when the client switched the automations on. Each step is isolated: a failure never undoes the prediction.
    Offers are only DRAFTED automatically; sending still needs a human approval."""
    owner, cfg, done = run["owner"], storage.get_config(run["owner"]), {}
    try:
        n = ctx["alerts"]["at_risk_count"]
        if cfg["auto_offers"] and n:
            orun = storage.create_run("offers", owner, parent_id=run_id, dataset_id=run["dataset_id"], model_id=run["model_id"])
            run_offers(orun["id"])
            st = storage.get_run(orun["id"])["state"]
            audit(run_id, "auto_offers_triggered", state=st, offers_run=orun["id"], customers=n,
                  justification=f"{n} customers scored at or above the alert threshold {ctx['alerts']['threshold']}; each offer records its own reason. Awaiting approval.")
            done["offers"] = {"run_id": orun["id"], "state": st}
        if cfg["crm_auto_push"] and crm.get_connection(owner):
            done["crm"] = crm.push_prediction(run_id, owner)
        if cfg["auto_retrain"] and ctx["alerts"]["drift"]["status"] != "stable":
            done["retrain"] = maybe_retrain(owner, "drift detected")
    except Exception as e:                                          # automation must never break scoring
        done["error"] = f"{type(e).__name__}: {e}"
        audit(run_id, "automation_error", reason=done["error"])
    if done:
        r = storage.get_run(run_id)
        storage.update_run(run_id, result={**r["result"], "automation": done})


# ----------------------------------------------- retraining (schedule or drift)
def maybe_retrain(owner: str, reason: str) -> dict:
    """Retrain on the client's newest training file, but only if it is newer than the active model (no point retraining on the same data)."""
    active = storage.q1("SELECT id, created FROM models WHERE active=1 AND owner=?", (owner,))
    ds = storage.q1("SELECT id, name, created FROM datasets WHERE owner=? AND COALESCE(purpose,'train')='train' ORDER BY created DESC LIMIT 1", (owner,))
    if not ds:
        return {"started": False, "reason": "no training file uploaded"}
    if active and ds["created"] <= active["created"]:
        return {"started": False, "reason": f"{reason}: upload newer labelled data as a training file, then it retrains automatically"}
    busy = storage.q1("SELECT id FROM runs WHERE owner=? AND kind='train' AND state IN ('Queued','Running')", (owner,))
    if busy:
        return {"started": False, "reason": "a training run is already in progress"}
    r = storage.create_run("train", owner, dataset_id=ds["id"])
    audit(r["id"], "auto_retrain_triggered", reason=reason, dataset=ds["name"])
    run_training(r["id"])
    return {"started": True, "run_id": r["id"], "reason": reason, "state": storage.get_run(r["id"])["state"]}


def scheduled_retrains() -> list:
    """Called hourly by the scheduler thread: every client with auto_retrain on and a retrain_days interval that has elapsed."""
    out = []
    for o in storage.q("SELECT owner FROM user_config WHERE key='auto_retrain' AND value IN ('1','1.0')"):
        cfg = storage.get_config(o["owner"])
        if not cfg["retrain_days"]:
            continue
        last = storage.q1("SELECT created FROM runs WHERE owner=? AND kind='train' ORDER BY created DESC LIMIT 1", (o["owner"],))
        if last and (datetime.now(timezone.utc) - datetime.fromisoformat(last["created"])).days < cfg["retrain_days"]:
            continue
        out.append({"owner": o["owner"], **maybe_retrain(o["owner"], "scheduled")})
    return out


# --------------------------------------------------------------- 3. OFFERS
def run_offers(run_id: str) -> None:
    def body():
        run = storage.get_run(run_id)
        pid = run["parent_id"]
        pred = storage.get_run(pid)
        assess = []
        for r in storage.q("SELECT * FROM assessments WHERE run_id=?", (pid,)):
            assess.append(dict(customer_id=r["customer_id"], plan=r["plan"], churn_score=r["score"], risk_level=r["level"],
                               top_factors=storage.L(r["factors"], []), monthly_charges=r["revenue"], clv_band=r["clv_band"]))
        contacts = {r["customer_id"]: r for r in storage.q("SELECT * FROM contacts WHERE run_id=?", (pid,))}
        audit(run_id, "offer_generation_started", engine="langgraph", prediction=pid)
        ctx = _run_graph([A.OfferAgent(), A.MessageAgent()], run_id,
                         {"assessments": assess, "contacts": contacts, "domain": pred["result"]["dashboard"]["domain"]})
        storage.run_sql("DELETE FROM offers WHERE run_id=?", (pid,))
        storage.many("INSERT INTO offers VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                     [(pid, cid, o["offer_type"], o["incentive_pct"], o["plan_tier"], o["cost"], o["rationale"], o.get("subject", ""),
                       o.get("body", ""), "Pending", None, None) for cid, o in ctx["offers"].items()])
        storage.update_run(run_id, state="Completed", finished=now(),
                           result={**ctx["offer_summary"], **ctx["message_summary"], "prediction_run": pid})
        audit(run_id, "offers_ready", **ctx["offer_summary"])
    _finish(run_id, body)


# ---------------------------------------------------------------- 4. SEND
def run_send(run_id: str, customer_ids: Optional[list], confirm_consent: bool) -> None:
    def body():
        run = storage.get_run(run_id)
        pid = run["parent_id"]
        pred = storage.get_run(pid)
        audit(run_id, "email_send_started", engine="langgraph", prediction=pid)
        ctx = _run_graph([A.PreflightAgent(), A.DeliveryAgent()], run_id,
                         {"pred_run_id": pid, "customer_ids": customer_ids, "confirm_consent": confirm_consent,
                          "contact_columns": pred["result"].get("contact_columns", {})})
        skipped = {}
        for _, r in ctx["skipped"]:
            skipped[r] = skipped.get(r, 0) + 1
        from . import mailer
        storage.update_run(run_id, state="Completed", finished=now(),
                           result={"sent": ctx["send_result"], "skipped_reasons": skipped, "email_mode": mailer.mode()})
        audit(run_id, "email_send_finished", **ctx["send_result"])
    _finish(run_id, body)
