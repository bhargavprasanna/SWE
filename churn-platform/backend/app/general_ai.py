"""General-AI fallback for test files whose columns do not match the trained model.

Two stages, tried in order:

1. **Column mapping** (needs at least 70% of the model's columns) - work out which column in the new file plays the role of each column the model was
   trained on (``months_active`` -> ``tenure_months``), rename them and score with the *trained* model.
   Groq proposes the mapping from column names, types and aggregate statistics only. A deterministic matcher
   (name similarity + type + value range) runs first and also acts as the fallback when Groq is unavailable.
   Every suggestion is checked against the data before it is accepted.
2. **Fresh scoring** - when too few columns can be mapped, the file is scored on its *own* columns with the
   transparent rule-based method (Groq only helps interpret the columns). Results are labelled "AI estimate,
   not validated".

Privacy: no customer values, names, emails or phone numbers are ever put in a prompt.
"""
from __future__ import annotations

import difflib
import json
import re
from typing import Optional

import numpy as np
import pandas as pd
from pydantic import BaseModel, Field

from . import llm
from .features import BIN, detect_roles, find_col, norm, toks

MIN_COVERAGE = 0.7      # share of the model's columns that must be matched before the trained model is used

# words that mean the same thing in different customer files
SYN = [
    {"tenure", "months", "month", "age", "duration", "membership", "since", "lifetime"},
    {"charges", "charge", "fee", "fees", "price", "bill", "billing", "amount", "revenue", "mrr", "arpu", "spend", "spent", "cost"},
    {"logins", "login", "sessions", "session", "visits", "visit", "opens", "open", "activity", "usage", "active", "engagement"},
    {"support", "tickets", "ticket", "complaints", "complaint", "calls", "contacts", "issues"},
    {"payment", "payments", "overdue", "late", "failed", "dispute", "billing"},
    {"orders", "order", "purchases", "purchase", "transactions", "transaction"},
    {"plan", "tier", "subscription", "package", "membership", "contract"},
    {"hours", "hrs", "time", "minutes", "listening", "watch", "watched", "streaming"},
]


def _syn_group(tokens: set) -> set:
    return {i for i, g in enumerate(SYN) if tokens & g}


def name_similarity(a: str, b: str) -> float:
    if norm(a) == norm(b):
        return 1.0
    ta, tb = set(toks(a)), set(toks(b))
    jac = len(ta & tb) / max(len(ta | tb), 1)
    seq = difflib.SequenceMatcher(None, norm(a), norm(b)).ratio()
    syn = 0.65 if (_syn_group(ta) & _syn_group(tb)) else 0.0
    return max(jac, seq * 0.9, syn)


def _is_numeric(s: pd.Series) -> bool:
    if pd.api.types.is_bool_dtype(s):
        return False
    return bool(pd.to_numeric(s, errors="coerce").notna().mean() > 0.9)


def _is_boolean(s: pd.Series) -> bool:
    v = s.dropna().astype(str).str.strip().str.lower()
    return bool(0 < v.nunique() <= 3 and v.isin(BIN.keys()).all())


def compatible(kind: str, s: pd.Series) -> bool:
    """Can this column play a model column of the given kind (numeric / boolean / categorical / date)?"""
    if kind == "boolean":
        return _is_boolean(s)
    if kind == "numeric":
        return _is_numeric(s)
    if kind == "date":
        return bool(pd.to_datetime(s, errors="coerce").notna().mean() > 0.9)
    return bool(not _is_numeric(s) and s.nunique(dropna=True) <= 30 or s.nunique(dropna=True) <= 12)


def model_columns(spec: dict) -> dict[str, dict]:
    """The columns a model expects, with their kind and the training median (an aggregate)."""
    out = {}
    for c, med in spec["numeric"].items():
        out[c] = {"kind": "date" if c in spec.get("dates", {}) else "numeric", "median": med}
    for c in spec["boolean"]:
        out[c] = {"kind": "boolean", "median": None}
    for c, levels in spec["categorical"].items():
        out[c] = {"kind": "categorical", "median": None, "levels": levels[:8]}
    return out


def _range_fit(med: Optional[float], s: pd.Series) -> float:
    """0..1: how close the file's median is to the training median (same order of magnitude)."""
    if med is None:
        return 0.5
    x = pd.to_numeric(s, errors="coerce").median()
    if pd.isna(x) or (x == 0 and med == 0):
        return 0.5
    if x == 0 or med == 0:
        return 0.2
    r = abs(x / med)
    return float(max(0.0, 1 - abs(np.log10(r)) / 1.5))


def deterministic_mapping(spec: dict, df: pd.DataFrame, skip: set = frozenset()) -> dict[str, tuple[str, float]]:
    """model column -> (file column, confidence). Greedy best-first so no file column is used twice."""
    want = model_columns(spec)
    used = set(skip)
    cands = []
    for m, info in want.items():
        for t in df.columns:
            if t in used:
                continue
            s = df[t]
            if not compatible(info["kind"], s):
                continue
            sim = name_similarity(m, t)
            if sim < 0.45:
                continue
            score = 0.75 * sim + 0.25 * (_range_fit(info["median"], s) if info["kind"] == "numeric" else 0.5)
            cands.append((score, m, t))
    out: dict[str, tuple[str, float]] = {}
    for score, m, t in sorted(cands, reverse=True):
        if m in out or t in used or score < 0.5:
            continue
        out[m] = (t, round(float(score), 2))
        used.add(t)
    return out


class MapPair(BaseModel):
    model_column: str
    file_column: str
    confidence: float = Field(default=0.5, description="0 to 1")


class MapGuess(BaseModel):
    pairs: list[MapPair] = Field(default_factory=list)


def _profile(df: pd.DataFrame, cols) -> list[dict]:
    out = []
    for c in cols:
        s = df[c]
        d = {"name": str(c), "numeric": _is_numeric(s), "unique": int(s.nunique(dropna=True)),
             "null_share": round(float(s.isna().mean()), 3)}
        if d["numeric"]:
            x = pd.to_numeric(s, errors="coerce")
            d["median"] = round(float(x.median()), 3) if x.notna().any() else None
        out.append(d)
    return out


def ai_mapping(spec: dict, df: pd.DataFrame, unmatched: list[str], free: list[str]) -> dict[str, tuple[str, float]]:
    """Ask Groq to pair the still-unmatched model columns with unused file columns (metadata only)."""
    if not unmatched or not free or not llm.groq_configured():
        return {}
    want = model_columns(spec)
    prompt = ("You are the schema-matching specialist of a churn-prediction system. A model was trained on the 'model "
              "columns'. A new file has different column names. Pair each model column with the file column that "
              "most likely holds the same kind of information. Only pair when you are reasonably sure; leave the "
              "rest out. Use each file column at most once. You see names, types and aggregates only.\n"
              f"Model columns: {json.dumps([{'name': m, 'kind': want[m]['kind'], 'training_median': want[m]['median'], 'example_levels': want[m].get('levels')} for m in unmatched])}\n"
              f"File columns: {json.dumps(_profile(df, free))}")
    res = llm.invoke_structured(prompt, MapGuess, "You match dataset columns. Be conservative.")
    out: dict[str, tuple[str, float]] = {}
    used: set = set()
    if not res:
        return out
    for p in res.pairs:
        m, t = p.model_column, find_col(df, p.file_column)
        # never trust the model blindly: both columns must exist, be unused, and the data must fit the role
        if m in unmatched and m not in out and t in free and t not in used and compatible(want[m]["kind"], df[t]):
            out[m] = (t, round(float(min(max(p.confidence, 0), 1)), 2))
            used.add(t)
    return out


PRIVATE_ROLES = {"id", "email", "phone", "name", "consent", "label"}


def private_columns(df: pd.DataFrame) -> set:
    """Identifier and contact columns: never matched to model columns and never described to Groq (not even their averages)."""
    return {c for c, r in detect_roles(df).items() if r in PRIVATE_ROLES}


def build_mapping(spec: dict, df: pd.DataFrame) -> dict:
    """Combine exact-name matches, deterministic matches and Groq suggestions."""
    want = model_columns(spec)
    hidden = private_columns(df)
    exact = {m: find_col(df, m) for m in want if find_col(df, m) and find_col(df, m) not in hidden}
    pairs: dict[str, dict] = {m: {"file_column": t, "by": "name", "confidence": 1.0} for m, t in exact.items()}
    taken = set(exact.values()) | hidden
    for m, (t, conf) in deterministic_mapping(spec, df, skip=taken).items():
        pairs[m] = {"file_column": t, "by": "similar name", "confidence": conf}
        taken.add(t)
    ai_used = False
    left = [m for m in want if m not in pairs]
    free = [c for c in df.columns if c not in taken]
    try:
        suggestions = ai_mapping(spec, df, left, free)
    except Exception:                      # Groq down, rate-limited or answering nonsense: carry on with the built-in matching
        suggestions = {}
    for m, (t, conf) in suggestions.items():
        pairs[m] = {"file_column": t, "by": "Groq", "confidence": conf}
        ai_used = True
    return {"pairs": pairs, "unmatched": [m for m in want if m not in pairs], "ai_used": ai_used,
            "coverage": round(len(pairs) / max(len(want), 1), 2)}


def remap(df: pd.DataFrame, pairs: dict) -> pd.DataFrame:
    """Rename file columns to the names the model expects (an unrelated column that already has such a name is parked)."""
    out = df.copy()
    sources = {p["file_column"] for p in pairs.values()}
    for m, p in pairs.items():
        t = p["file_column"]
        if m == t:
            continue
        if m in out.columns and m not in sources:
            out = out.rename(columns={m: m + "__original"})
        out = out.rename(columns={t: m})
    return out


def strip_labels(df: pd.DataFrame) -> pd.DataFrame:
    """Fresh scoring never trains on the test file, so any label-like column is dropped."""
    roles = detect_roles(df)
    return df.drop(columns=[c for c, r in roles.items() if r == "label"])
