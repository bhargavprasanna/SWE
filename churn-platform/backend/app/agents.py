"""Specialist agents. Each is a small class with ``execute(ctx) -> ctx``; the LangGraph
workflows in workflows.py wire them together.

Training   : DataAgent(fit) -> MLAgent -> ModelReviewAgent
Prediction : DataAgent(apply) -> RiskAgent -> MonitorAgent -> InsightAgent
Offers     : OfferAgent -> MessageAgent
Sending    : PreflightAgent -> DeliveryAgent
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import numpy as np
import pandas as pd
from pydantic import BaseModel, Field
from sklearn.base import clone
from sklearn.calibration import CalibratedClassifierCV
from sklearn.ensemble import ExtraTreesClassifier, GradientBoostingClassifier, RandomForestClassifier, StackingClassifier, VotingClassifier
from sklearn.inspection import permutation_importance
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score, balanced_accuracy_score, f1_score, precision_score, recall_score, roc_auc_score
from sklearn.model_selection import cross_val_score, train_test_split
from sklearn.naive_bayes import GaussianNB
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.svm import SVC

from . import llm, mailer, storage
from .errors import EmailError, TransientError, ValidationError
from .features import (EMAIL_RE, ROLES, _email_share, apply_spec, detect_domain, detect_roles, fit_spec,
                       parse_label, side_columns)
from .storage import now


class Agent:
    name = "Agent"
    llm_powered = False

    def execute(self, ctx: dict) -> dict:  # pragma: no cover - interface
        raise NotImplementedError

    def validate(self, ctx: dict) -> None:
        pass


# =============================================================== DataAgent
class ColumnGuess(BaseModel):
    name: str
    role: str = Field(description="id|label|plan|revenue|email|phone|consent|name|feature|drop")
    risk_direction: int = Field(default=0, description="-1 if higher values mean LOWER churn risk, 1 if higher means HIGHER, else 0")


class SchemaGuess(BaseModel):
    domain: str = Field(default="", description="music_streaming|video_streaming|e_commerce|telecom/saas|generic_subscription")
    columns: list[ColumnGuess] = Field(default_factory=list)


def _accept_role(df: pd.DataFrame, c: str, r: str, current: dict) -> bool:
    """Never trust the LLM blindly: confirm its suggestion against the actual data."""
    s, n = df[c], max(len(df), 1)
    nu = s.nunique(dropna=True)
    numeric = pd.api.types.is_numeric_dtype(s) and not pd.api.types.is_bool_dtype(s)
    if r == "label":
        return "label" not in current.values() and nu <= 3 and parse_label(s).notna().mean() > .9
    if r == "id":
        return "id" not in current.values() and nu > .9 * n
    if r == "email":
        return _email_share(s) >= .3
    if r == "revenue":
        return numeric
    if r == "plan":
        return nu <= 30
    if r == "name":
        return not numeric and nu > .5 * n
    return r in ROLES


def llm_schema(df: pd.DataFrame, current: dict):
    """Groq reads column *metadata only* (names, types, counts) - never customer values."""
    desc = [{"name": str(c), "dtype": str(df[c].dtype), "unique": int(df[c].nunique()),
             "null_share": round(float(df[c].isna().mean()), 3)} for c in df.columns]
    prompt = ("You are the data-schema specialist in a customer churn multi-agent workflow. Using ONLY this column metadata "
              "(no customer records), assign every column a role and a risk direction, and name the business domain.\n"
              f"Columns: {json.dumps(desc)}")
    return llm.invoke_structured(prompt, SchemaGuess, "You classify dataset columns. Be conservative: use 'feature' when unsure.")


class DataAgent(Agent):
    name = "DataAgent"
    llm_powered = True

    def execute(self, ctx):
        if ctx["mode"] == "fit":
            return self._fit(ctx)
        return self._apply(ctx)

    def _fit(self, ctx):
        df = ctx["raw"].copy()
        df.columns = [str(c).strip() for c in df.columns]
        log: list[str] = []
        roles = detect_roles(df)
        domain, dirs = detect_domain(df.columns), {}
        guess = llm_schema(df, roles)
        if guess:
            for g in guess.columns:
                if g.name in df.columns and g.role in ROLES and _accept_role(df, g.name, g.role, roles) and roles.get(g.name) != "label":
                    roles[g.name] = g.role
                if g.name in df.columns and g.risk_direction in (-1, 0, 1) and g.risk_direction:
                    dirs[g.name] = g.risk_direction
            domain = guess.domain or domain
            log.append("Schema interpreted with Groq assistance (column names/types only)")
        spec, X, y, ids, df2 = fit_spec(df, roles, dirs, domain, log)
        ctx.update(spec=spec, X=X, y=y, ids=ids, domain=domain, llm_schema_used=bool(guess), quality={
            "records": len(df2), "missing_values": spec["train_missing"], "schema_status": "Valid", "log": log,
            "roles": {c: r for c, r in spec["roles"].items()}, "domain": domain, "n_features": X.shape[1],
            "has_labels": y is not None and int(y.notna().sum()) > 0,
            "contact_columns": {k: spec[f"{k}_col"] for k in ("email", "name", "phone", "consent") if spec.get(f"{k}_col")}})
        return ctx

    def _apply(self, ctx):
        spec = ctx["bundle"]["spec"]
        raw = ctx["raw"].copy()
        raw.columns = [str(c).strip() for c in raw.columns]
        df, ids, plan, rev, revc, contacts, cc = side_columns(spec, raw)
        if len(df) < 1:
            raise ValidationError("The file has no customer rows.")
        X, rep = apply_spec(spec, df)
        log = []
        if rep["missing_columns"]:
            log.append(f"Columns missing from this file were filled with training medians: {rep['missing_columns'][:8]}")
        if rep["unseen_levels"]:
            log.append(f"Unseen category values treated as 'other': {rep['unseen_levels']}")
        ctx.update(ids=ids, X=X, plan=plan, revenue=rev, revenue_col=revc, contacts=contacts, apply_report=rep,
                   quality={"records": len(df), "missing_values": int(X.isna().sum().sum()), "schema_status": "Valid",
                            "log": log, "roles": {}, "domain": spec["domain"], "n_features": X.shape[1],
                            "contact_columns": cc})
        return ctx

    def validate(self, ctx):
        assert len(ctx["ids"]) == len(ctx["X"])


# ================================================================ MLAgent
def build_candidates(n: int) -> dict:
    base = {
        "random_forest": RandomForestClassifier(200, class_weight="balanced", random_state=42, n_jobs=-1),
        "extra_trees": ExtraTreesClassifier(200, class_weight="balanced", random_state=42, n_jobs=-1),
        "gradient_boosting": GradientBoostingClassifier(random_state=42),
        "logistic_regression": make_pipeline(StandardScaler(), LogisticRegression(max_iter=2000, class_weight="balanced")),
        "naive_bayes": make_pipeline(StandardScaler(), GaussianNB()),
        "svm": make_pipeline(StandardScaler(), CalibratedClassifierCV(SVC(class_weight="balanced", random_state=42), cv=3, ensemble=False)),
    }
    if n > 6000:
        base.pop("svm")  # SVM scales poorly on very large uploads
    est = list(base.items())
    base["ensemble_voting"] = VotingClassifier(est, voting="soft")
    base["ensemble_stacking"] = StackingClassifier(est, final_estimator=LogisticRegression(max_iter=1000), cv=3)
    return base


class MLAgent(Agent):
    """Trains eight candidates (6 base + 2 ensembles), selects the best on held-out ROC-AUC (cross-validated AUC is reported too)."""
    name = "MLAgent"

    def execute(self, ctx):
        X, y, spec = ctx["X"], ctx.get("y"), ctx["spec"]
        mu, sd = X.mean(), X.std().replace(0, 1).fillna(1)
        bundle: dict[str, Any] = {"spec": spec, "mu": mu.to_dict(), "sd": sd.to_dict(), "feature_names": list(X.columns)}
        if y is not None and y.notna().sum() >= 50 and y.nunique() == 2 and y.value_counts().min() >= 10:
            m = y.notna()
            Xl, yl = X[m], y[m].astype(int)
            Xtr, Xte, ytr, yte = train_test_split(Xl, yl, test_size=.25, stratify=yl, random_state=42)
            fitted, res = {}, {}
            for k, mdl in build_candidates(len(Xl)).items():
                mdl.fit(Xtr, ytr)
                p = mdl.predict_proba(Xte)[:, 1]
                pred = (p >= .5).astype(int)
                fitted[k] = mdl
                res[k] = {a: round(float(b), 3) for a, b in dict(
                    accuracy=accuracy_score(yte, pred), balanced_accuracy=balanced_accuracy_score(yte, pred), recall=recall_score(yte, pred),
                    precision=precision_score(yte, pred, zero_division=0), f1=f1_score(yte, pred),
                    roc_auc=roc_auc_score(yte, p)).items()}
                try:        # stability check on the training part only (the stacking ensemble already cross-validates internally)
                    res[k]["cv_auc"] = None if k == "ensemble_stacking" else round(float(cross_val_score(clone(mdl), Xtr, ytr, cv=3, scoring="roc_auc").mean()), 3)
                except Exception:
                    res[k]["cv_auc"] = None
            best = max(res, key=lambda k: (res[k]["roc_auc"], res[k]["f1"]))
            pi = permutation_importance(fitted[best], Xte, yte, scoring="roc_auc", n_repeats=3, random_state=42, n_jobs=1).importances_mean
            imp = np.clip(pi, 0, None)
            imp = imp / imp.sum() if imp.sum() > 0 else np.ones(X.shape[1]) / X.shape[1]
            final = clone(fitted[best]).fit(Xl, yl)           # refit on all labelled rows
            probs = final.predict_proba(X)[:, 1]
            sign = np.array([np.sign(np.corrcoef(Xl[c], yl)[0, 1]) if Xl[c].std() > 0 else 0 for c in X.columns])
            mode = "trained_model"
            metrics = {"selected": best, "selection_metric": "roc_auc (held-out 25%)", "held_out": res,
                       "n_train": int(len(Xtr)), "n_test": int(len(Xte)), "churn_rate": round(float(yl.mean()), 3)}
            bundle.update(estimator=final, ref_q=None)
        else:  # cold start: transparent rule-based fallback
            sg = spec["signs"]
            sign = np.array([sg.get(c, 0) for c in X.columns], float)
            w = np.abs(sign)
            if w.sum() == 0:
                raise ValidationError("No churn labels and no recognisable engagement/risk columns for rule-based scoring.")
            imp = w / w.sum()
            qs = np.linspace(0, 1, 101)
            ref_q = np.vstack([np.quantile(X[c].values, qs) for c in X.columns])
            probs = rule_scores(ref_q, imp, sign, X.values)
            mode = "rule_based_fallback"
            metrics = {"selected": "rule_based_fallback",
                       "note": "No labelled churn outcomes: scores are transparent heuristics and are NOT validated. Retrain once labels exist."}
            bundle.update(estimator=None, ref_q=ref_q)
        probs = np.asarray(probs)
        bundle.update(imp=np.asarray(imp), sign=np.asarray(sign), mode=mode, metrics=metrics, trained_at=now(),
                      train_mean_score=float(probs.mean()),
                      train_hist=(np.histogram(probs, bins=10, range=(0, 1))[0] / len(probs)).tolist(),
                      version="m-" + hashlib.md5((mode + str(list(X.columns)) + now()).encode()).hexdigest()[:8] + time.strftime("-%Y%m%d"))
        ctx["bundle"] = bundle
        return ctx

    def validate(self, ctx):
        assert 0 <= ctx["bundle"]["train_mean_score"] <= 1


def rule_scores(ref_q, imp, sign, Xv):
    qs = np.linspace(0, 1, 101)
    pct = np.column_stack([np.interp(Xv[:, j], ref_q[j], qs) for j in range(Xv.shape[1])])
    return np.clip((pct * (imp * sign)).sum(axis=1) + imp[sign < 0].sum(), 0, 1)


class ReviewText(BaseModel):
    summary: str
    cautions: list[str] = Field(default_factory=list)


class ModelReviewAgent(Agent):
    """Groq writes a plain-language model card from aggregate metrics only."""
    name = "ModelReviewAgent"
    llm_powered = True

    def execute(self, ctx):
        b = ctx["bundle"]
        m = b["metrics"]
        facts = {"mode": b["mode"], "selected_model": m.get("selected"), "churn_rate": m.get("churn_rate"),
                 "held_out_metrics": m.get("held_out", {}).get(m.get("selected")), "n_features": len(b["feature_names"]),
                 "top_features": [b["feature_names"][i] for i in np.argsort(-b["imp"])[:5]]}
        res = llm.invoke_structured(
            "Write a 2-sentence plain-English model summary for a business reader and up to 3 short cautions "
            "(e.g. unvalidated heuristics, class imbalance, need for human review). Use ONLY these facts; do not "
            "invent numbers or promise results: " + json.dumps(facts), ReviewText)
        if res:
            b["ai_review"] = {"summary": res.summary, "cautions": res.cautions[:3], "provider": "Groq"}
        else:
            top = ", ".join(facts["top_features"][:3])
            b["ai_review"] = {"summary": (f"The {str(m.get('selected')).replace('_', ' ')} model was selected from six candidates; the strongest signals are {top}."
                                          if b["mode"] == "trained_model" else
                                          f"No churn labels were available, so a transparent rule-based score built on {top} is used."),
                              "cautions": ["Validate on representative data before acting.", "Keep a human in the loop for outreach."],
                              "provider": "Local fallback"}
        return ctx


# =============================================================== RiskAgent
def level_of(score: float, cfg: dict) -> str:
    return "High" if score >= cfg["high_threshold"] else "Medium" if score >= cfg["medium_threshold"] else "Low"


class RiskAgent(Agent):
    """Scores customers with the saved model; explains each score with its top drivers."""
    name = "RiskAgent"

    def execute(self, ctx):
        b, X, cfg = ctx["bundle"], ctx["X"], ctx["cfg"]
        cols = b["feature_names"]
        mu = pd.Series(b["mu"])[cols].values
        sd = pd.Series(b["sd"])[cols].values
        Xv = X[cols].values.astype(float)
        probs = b["estimator"].predict_proba(X[cols])[:, 1] if b["estimator"] is not None else rule_scores(b["ref_q"], b["imp"], b["sign"], Xv)
        Z = np.clip((Xv - mu) / np.where(sd == 0, 1, sd), -4, 4)
        contrib = Z * (b["imp"] * b["sign"])
        revenue = ctx.get("revenue")
        out = []
        rev_known = [r for r in (revenue if revenue is not None else []) if not np.isnan(r)]
        t1, t2 = np.percentile(rev_known, [33, 66]) if len(rev_known) > 3 else (None, None)
        for i, cid in enumerate(ctx["ids"]):
            s = float(probs[i])
            order = np.argsort(-contrib[i])[:3]
            factors = [{"feature": cols[j], "direction": ("is" if "=" in cols[j] else "high") if Z[i][j] > 0 else ("is not" if "=" in cols[j] else "low"),
                        "impact": round(float(contrib[i][j]), 4)} for j in order if contrib[i][j] > 0]
            rev = None if revenue is None or np.isnan(revenue[i]) else float(revenue[i])
            clv = "n/a" if rev is None or t1 is None else "Low" if rev <= t1 else "Medium" if rev <= t2 else "High"
            out.append(dict(customer_id=str(cid), plan=str(ctx["plan"][i]), churn_score=round(s, 3), risk_level=level_of(s, cfg),
                            top_factors=factors, monthly_charges=rev, clv_band=clv, model_version=b["version"]))
        ctx["assessments"], ctx["probs"], ctx["Z"] = out, probs, Z
        return ctx

    def validate(self, ctx):
        assert np.all((ctx["probs"] >= 0) & (ctx["probs"] <= 1))


def factor_text(f: dict) -> str:
    return f"{f['direction']} {f['feature'].replace('=', ' ')}" if "=" not in f["feature"] else f"{f['feature'].split('=')[0]} {f['direction']} {f['feature'].split('=', 1)[1]}"


# ============================================================= MonitorAgent
def psi(expected: np.ndarray, actual: np.ndarray) -> float:
    e, a = np.clip(expected, 1e-4, None), np.clip(actual, 1e-4, None)
    return float(np.sum((a - e) * np.log(a / e)))


class MonitorAgent(Agent):
    """FR-04: flags at-risk customers and watches for model drift; can notify the team by email."""
    name = "MonitorAgent"

    def execute(self, ctx):
        cfg, b, A = ctx["cfg"], ctx["bundle"], ctx["assessments"]
        at_risk = sorted([a for a in A if a["churn_score"] >= cfg["alert_threshold"]], key=lambda a: -a["churn_score"])
        mean_now = float(np.mean([a["churn_score"] for a in A]))
        shift = mean_now - b["train_mean_score"]
        hist = np.histogram(ctx["probs"], bins=10, range=(0, 1))[0] / len(A)
        score_psi = psi(np.array(b["train_hist"]), hist)
        cols = b["feature_names"]
        z_shift = (ctx["X"][cols].mean() - pd.Series(b["mu"])[cols]) / pd.Series(b["sd"])[cols].replace(0, 1)
        moved = [{"feature": c, "shift_in_std": round(float(v), 2)} for c, v in z_shift.abs().sort_values(ascending=False).head(3).items() if v > .5]
        drifted = abs(shift) > cfg["drift_threshold"] or score_psi > .25
        alerts = {"at_risk_count": len(at_risk), "threshold": cfg["alert_threshold"],
                  "items": [{"customer_id": a["customer_id"], "score": a["churn_score"], "level": a["risk_level"],
                             "reason": ", ".join(factor_text(f) for f in a["top_factors"]) or "general risk"} for a in at_risk[:100]],
                  "drift": {"status": "DRIFT DETECTED" if drifted else "stable", "mean_score_now": round(mean_now, 3),
                            "mean_score_training": round(b["train_mean_score"], 3), "mean_shift": round(shift, 3),
                            "score_psi": round(score_psi, 3), "moved_features": moved,
                            "recommendation": "Retrain the model on recent labelled data." if drifted else "No action needed."}}
        alerts["team_notification"] = self._notify(ctx, alerts)
        ctx["alerts"] = alerts
        return ctx

    @staticmethod
    def _notify(ctx, alerts):
        owner = storage.get_user(ctx.get("owner") or "")
        to = owner["email"] if owner else ""             # the client's own sign-in address; one client's alerts never reach another
        if not to or (alerts["at_risk_count"] == 0 and alerts["drift"]["status"] == "stable"):
            return {"sent": False, "reason": "no account email" if not to else "nothing to report"}
        top = "\n".join(f"  - {i['customer_id']}: score {i['score']} ({i['reason']})" for i in alerts["items"][:10])
        body = (f"Churn monitoring summary for prediction run {ctx['run_id']}\n\nAt-risk customers (score >= {alerts['threshold']}): "
                f"{alerts['at_risk_count']}\nModel drift: {alerts['drift']['status']} - {alerts['drift']['recommendation']}\n\nTop customers:\n{top}\n")
        try:
            r = mailer.send_one(to, f"[Churn alert] {alerts['at_risk_count']} at-risk customers", body)
            return {"sent": True, "mode": r["mode"], "to": to}
        except (TransientError, EmailError) as e:
            return {"sent": False, "reason": str(e)}


# ============================================================ InsightAgent
class InsightText(BaseModel):
    insights: list[str]
    next_actions: list[str]


class InsightAgent(Agent):
    """Dashboard KPIs, business insights, and a Groq-written analyst summary (aggregates only)."""
    name = "InsightAgent"
    llm_powered = True

    def execute(self, ctx):
        A, b = ctx["assessments"], ctx["bundle"]
        n = len(A)
        lv = lambda l: sum(a["risk_level"] == l for a in A)
        fc, plans = {}, {}
        for a in A:
            if a["risk_level"] == "High":
                for f in a["top_factors"]:
                    fc[f["feature"]] = fc.get(f["feature"], 0) + 1
            p = plans.setdefault(a["plan"], dict(plan=a["plan"], customers=0, score=0.0, high=0))
            p["customers"] += 1; p["score"] += a["churn_score"]; p["high"] += a["risk_level"] == "High"
        by_plan = sorted([dict(plan=p["plan"], customers=p["customers"], avg_score=round(p["score"] / p["customers"], 3),
                               high_share=round(p["high"] / p["customers"], 3)) for p in plans.values()], key=lambda x: -x["avg_score"])
        hi = [a["monthly_charges"] for a in A if a["risk_level"] == "High" and a["monthly_charges"]]
        allrev = [a["monthly_charges"] for a in A if a["monthly_charges"]]
        rc = ctx.get("revenue_col")
        topf = sorted(fc.items(), key=lambda x: -x[1])[:5]
        m = b["metrics"]
        ins = [f"{lv('High')} of {n} customers ({lv('High')/n:.0%}) are high risk and {lv('Medium')} are medium risk."]
        if len(by_plan) > 1:
            ins.append(f"The '{by_plan[0]['plan']}' plan has the highest average churn score ({by_plan[0]['avg_score']}); '{by_plan[-1]['plan']}' has the lowest ({by_plan[-1]['avg_score']}).")
        if topf:
            ins.append(f"Most common driver among high-risk customers: {topf[0][0].replace('=', ' = ')} ({topf[0][1]} customers).")
        if hi and allrev:
            ins.append(f"High-risk customers account for {sum(hi)/sum(allrev):.0%} of total '{rc}' (an estimate, not measured revenue loss).")
        ins.append("Scores come from the " + (f"{m['selected'].replace('_', ' ')} model (held-out ROC-AUC {m['held_out'][m['selected']]['roc_auc']})." if "held_out" in m else "transparent rule-based fallback (unvalidated)."))
        hist = np.histogram([a["churn_score"] for a in A], bins=10, range=(0, 1))[0].tolist()
        dash = dict(customers_scored=n, high=lv("High"), medium=lv("Medium"), low=lv("Low"),
                    avg_score=round(float(np.mean([a["churn_score"] for a in A])), 3),
                    revenue_at_risk=(f"{sum(hi):,.0f} (estimate: sum of '{rc}' for High-risk customers)" if hi else "Estimate unavailable: no revenue field"),
                    top_factors=topf, by_plan=by_plan, score_hist=hist, insights=ins, domain=b["spec"]["domain"],
                    model={"version": b["version"], "mode": b["mode"], "metrics": m, "trained_at": b["trained_at"]},
                    quality=ctx["quality"], drift=ctx["alerts"]["drift"], alerts_count=ctx["alerts"]["at_risk_count"])
        safe = {"customers_scored": n, "high_risk": lv("High"), "medium_risk": lv("Medium"), "low_risk": lv("Low"),
                "average_churn_score": dash["avg_score"], "domain": dash["domain"], "top_risk_drivers": topf,
                "model_mode": b["mode"], "drift_status": dash["drift"]["status"]}
        res = llm.invoke_structured(
            "Act as the analytics specialist in a customer-retention multi-agent system. Write 3 concise business "
            "insights and 2 practical next actions using ONLY these aggregate metrics. Do not invent causes, claim "
            "causation, or promise churn reduction. Say so when scores are heuristic/unvalidated. " + json.dumps(safe), InsightText)
        if res:
            dash["ai_summary"] = {"insights": res.insights[:3], "next_actions": res.next_actions[:2], "provider": "Groq"}
        ctx["dashboard"] = dash
        return ctx


# ============================================================== OfferAgent
LOW_T = {"free", "trial", "basic", "starter", "lite", "student", "standard", "monthly"}
HIGH_T = {"premium", "pro", "plus", "family", "annual", "yearly", "gold", "platinum", "enterprise", "business", "vip", "unlimited", "prime", "duo"}
INCENTIVE = {("High", 0): ("1-month premium upgrade trial", .15), ("High", 1): ("20% off next 3 renewals", .20),
             ("High", 2): ("25% loyalty credit + dedicated success contact", .25), ("Medium", 0): ("bonus content / perks pack", .05),
             ("Medium", 1): ("10% renewal discount", .10), ("Medium", 2): ("early access + loyalty points", .08)}


def plan_tier(p: str) -> int:
    from .features import toks
    t = set(toks(p))
    return 2 if t & HIGH_T else 0 if t & LOW_T else 1


def driver_offer(feature: str, domain: str) -> str:
    from .features import toks
    t = set(toks(feature.split("=")[0]))
    if t & {"ad", "ads", "advert", "adverts"}: return "Ad-free week"
    if t & {"payment", "payments", "late", "failed", "overdue", "billing", "due"}: return "Flexible payment plan"
    if t & {"support", "ticket", "tickets", "complaint", "complaints"}: return "Priority support callback"
    if t & {"device", "devices", "profile", "profiles"}: return "Extra device/profile slot"
    if t & {"since", "inactive", "recency", "abandon", "abandoned"} or any(x.startswith(("listen", "watch", "song", "movie", "order", "login", "open", "session", "purchase", "cart")) for x in t):
        return {"music_streaming": "Personalised playlist refresh", "video_streaming": "Curated watchlist + recommendations",
                "e_commerce": "Free-shipping coupon on next order"}.get(domain, "Guided feature walkthrough")
    return "Account health check-in"


class OfferAgent(Agent):
    """Turns a finished prediction into proposed retention offers (plan tier x risk x driver)."""
    name = "OfferAgent"
    llm_powered = True

    def execute(self, ctx):
        dom, offers, segs = ctx["domain"], {}, {}
        for a in ctx["assessments"]:
            if a["risk_level"] == "Low":
                continue
            tier = plan_tier(a["plan"])
            inc, pct = INCENTIVE[(a["risk_level"], tier)]
            main = next((driver_offer(f["feature"], dom) for f in a["top_factors"]), "Account health check-in")
            m = a["monthly_charges"]
            offer = f"{main} + {inc}"
            driver = a["top_factors"][0] if a["top_factors"] else None
            offers[a["customer_id"]] = dict(offer_type=offer, incentive_pct=pct, plan_tier=["entry", "standard", "premium"][tier],
                                           cost=round(m * pct, 2) if m else None, rationale="", status="Pending",
                                           _seg=(a["risk_level"], tier, offer, driver["feature"] if driver else ""), _a=a)
        for cid, o in offers.items():
            segs.setdefault(o["_seg"], []).append(cid)
        top = sorted(segs, key=lambda s: -len(segs[s]))[:12]            # one Groq call per segment, not per customer
        notes = {}

        def rationale(seg):
            risk, tier, offer, drv = seg
            a = offers[segs[seg][0]]["_a"]
            facts = ", ".join(factor_text(f) for f in a["top_factors"]) or "general risk"
            return seg, llm.invoke_text(
                "Write exactly two concise, evidence-grounded sentences explaining why this retention offer fits customers like this. "
                "Do not promise retention, invent facts, or include personal data. "
                f"Plan tier: {['entry','standard','premium'][tier]}; risk: {risk}; observed drivers: {facts}; proposed offer: {offer}.")
        if llm.groq_configured():
            with ThreadPoolExecutor(max_workers=4) as ex:
                for seg, txt in ex.map(rationale, top):
                    if txt:
                        notes[seg] = txt
        for cid, o in offers.items():
            a = o.pop("_a")
            o["rationale"] = notes.get(o["_seg"]) or (
                f"{a['risk_level']} risk (score {a['churn_score']}) on the '{a['plan']}' plan, driven by "
                f"{', '.join(factor_text(f) for f in a['top_factors']) or 'general risk'}. The offer targets the main driver and "
                "scales the incentive to plan value. It is not a guarantee of retention.")
            o["rationale_source"] = "Groq" if o["_seg"] in notes else "Template"
            o.pop("_seg")
        ctx["offers"] = offers
        ctx["offer_summary"] = {"offers": len(offers), "groq_segments": len(notes),
                                "estimated_cost": round(sum(o["cost"] or 0 for o in offers.values()), 2)}
        return ctx

    def validate(self, ctx):
        assert all(o["offer_type"] for o in ctx["offers"].values())


# ============================================================ MessageAgent
class EmailCopy(BaseModel):
    subject: str
    body: str


FORBIDDEN = re.compile(r"\b(churn|risk|score|flagged|predict\w*|guarantee\w*|last chance|act now)\b", re.I)


def template_copy() -> EmailCopy:
    return EmailCopy(subject="A thank-you offer for you",
                     body=("Hi {first_name},\n\nThank you for being with us on the {plan} plan. As a thank-you, we would like to offer you: {offer}.\n\n"
                           "If you would like to use it, just reply to this email and our team will set it up for you.\n\nWarm regards,"))


def safe_copy(c: EmailCopy, offer: str) -> bool:
    """Guardrail: LLM drafts must keep the placeholders, stay short, never mention churn/scores, and invent no percentages."""
    allowed = set(re.findall(r"\d+%", offer))
    return ("{first_name}" in c.body and "{offer}" in c.body and 0 < len(c.subject) <= 90 and len(c.body) <= 1200
            and not FORBIDDEN.search(c.subject + c.body) and set(re.findall(r"\d+%", c.subject + c.body)) <= allowed)


class MessageAgent(Agent):
    """Drafts the customer email for each offer. Groq writes tone per segment; facts come from the offer itself."""
    name = "MessageAgent"
    llm_powered = True

    def execute(self, ctx):
        offers, contacts = ctx["offers"], ctx.get("contacts", {})
        segs: dict = {}
        for cid, o in offers.items():
            segs.setdefault((o["offer_type"], o["plan_tier"]), []).append(cid)
        copies, used = {}, 0
        for seg in sorted(segs, key=lambda s: -len(segs[s]))[:12]:
            offer, tier = seg
            if not llm.groq_configured():
                break
            c = llm.invoke_structured(
                "Write a short, warm, plain-text email (under 110 words) from a subscription business to a customer, presenting this "
                f"retention offer: '{offer}' for a {tier}-tier subscriber. Use the literal placeholders {{first_name}}, {{plan}} and {{offer}} "
                "(the offer text must appear via {offer}). Do NOT mention churn, risk, scores, predictions or that they were selected. "
                "Do not invent discounts or numbers. Do not guarantee anything. End with a reply-to-claim call to action and a sign-off "
                "without a name. Return a subject and a body.", EmailCopy, "You write honest, friendly customer emails.")
            if c and safe_copy(c, offer):
                copies[seg] = c; used += 1
        from .settings import env
        owner = storage.get_user(ctx.get("owner") or "")
        signoff = env("COMPANY_NAME") or (owner["name"] if owner and owner["name"] else "") or "Our team"        # the drafts are signed by the sender
        for cid, o in offers.items():
            c = copies.get(("%s" % o["offer_type"], o["plan_tier"])) or template_copy()
            first = (contacts.get(cid, {}).get("name") or "").strip().split(" ")[0] or "there"
            plan = next((a["plan"] for a in ctx["assessments"] if a["customer_id"] == cid), "")
            o["subject"] = c.subject
            o["body"] = c.body.replace("{first_name}", first).replace("{plan}", plan).replace("{offer}", o["offer_type"]).rstrip() + "\n" + signoff
            o["copy_source"] = "Groq" if ("%s" % o["offer_type"], o["plan_tier"]) in copies else "Template"
        ctx["message_summary"] = {"drafted": len(offers), "groq_segments": used}
        return ctx


# ===================================================== Preflight + Delivery
CONSENT_YES = {"1", "yes", "true", "y", "opt-in", "optin", "subscribed"}


class PreflightAgent(Agent):
    """Decides who may be emailed: approved, valid address, consent, not already contacted."""
    name = "PreflightAgent"

    def execute(self, ctx):
        rid, ids = ctx["pred_run_id"], ctx.get("customer_ids")
        offers = storage.q("SELECT * FROM offers WHERE run_id=? AND status='Approved'", (rid,))
        if ids:
            offers = [o for o in offers if o["customer_id"] in set(ids)]
        contacts = {r["customer_id"]: r for r in storage.q("SELECT * FROM contacts WHERE run_id=?", (rid,))}
        done = {r["customer_id"] for r in storage.q("SELECT customer_id FROM deliveries WHERE run_id=? AND status IN ('Sent','Dry run')", (rid,))}
        has_consent_col = "consent" in ctx["contact_columns"]
        sendable, skipped = [], []
        for o in offers:
            c = contacts.get(o["customer_id"], {})
            em = (c.get("email") or "").strip()
            reason = None
            if o["customer_id"] in done: reason = "Already sent"
            elif not em: reason = "No email address in the file"
            elif not EMAIL_RE.match(em): reason = "Invalid email address"
            elif has_consent_col and str(c.get("consent", "")).strip().lower() not in CONSENT_YES: reason = "Customer has not given consent"
            elif not has_consent_col and not ctx.get("confirm_consent"): reason = "Consent not confirmed"
            (skipped.append((o["customer_id"], reason)) if reason else sendable.append((o, em)))
        limit = int(ctx["cfg"]["email_batch_limit"])
        ctx["deferred"] = max(0, len(sendable) - limit)        # stay Approved; the next send picks them up
        ctx["sendable"], ctx["skipped"] = sendable[:limit], skipped
        return ctx


class DeliveryAgent(Agent):
    """Sends the approved emails over SMTP (or dry-run), with retries and idempotency."""
    name = "DeliveryAgent"

    def execute(self, ctx):
        rid, retries, results = ctx["pred_run_id"], int(ctx["cfg"]["max_retries"]), Counter()
        for cid, reason in ctx["skipped"]:
            if reason == "Already sent":
                results["Already sent"] += 1; continue
            storage.run_sql("INSERT INTO deliveries(run_id,customer_id,status,channel,ts,detail) VALUES(?,?,?,?,?,?) "
                            "ON CONFLICT(run_id,customer_id) DO UPDATE SET status=excluded.status, ts=excluded.ts, detail=excluded.detail",
                            (rid, cid, "Skipped", "email", now(), reason))
            storage.run_sql("UPDATE offers SET status='Skipped' WHERE run_id=? AND customer_id=?", (rid, cid))
            results["Skipped"] += 1
        with mailer.Mailer() as mm:
            for o, em in ctx["sendable"]:
                status, detail = "Failed", ""
                for attempt in range(retries + 1):
                    try:
                        r = mm.send(em, o["subject"], o["body"] + mailer.footer())
                        status, detail = ("Sent" if r["mode"] == "smtp" else "Dry run"), r.get("file", "")
                        break
                    except TransientError as e:
                        detail = str(e)
                        time.sleep(min(2 ** attempt * 0.5, 8))
                    except EmailError as e:
                        detail = str(e)
                        break
                storage.run_sql("INSERT INTO deliveries(run_id,customer_id,status,channel,ts,detail) VALUES(?,?,?,?,?,?) "
                                "ON CONFLICT(run_id,customer_id) DO UPDATE SET status=excluded.status, ts=excluded.ts, detail=excluded.detail",
                                (rid, o["customer_id"], status, "email", now(), detail))
                storage.run_sql("UPDATE offers SET status=? WHERE run_id=? AND customer_id=?",
                                (status if status != "Failed" else "Approved", rid, o["customer_id"]))
                results[status] += 1
        ctx["send_result"] = dict(results)
        if ctx.get("deferred"):
            ctx["send_result"]["Deferred"] = ctx["deferred"]
        return ctx
