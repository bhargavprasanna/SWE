"""Schema detection and a *persistable* feature specification.

The spec is learned once at training time and re-applied to any later CSV, so
prediction never depends on the scoring batch's own statistics (a bug in the
single-pass version of this project).
"""
from __future__ import annotations

import re
import warnings
from typing import Optional

import numpy as np
import pandas as pd

from .errors import ValidationError  # noqa: F401  (re-exported)


# ---------------------------------------------------------------- vocabulary
def toks(c) -> list[str]:
    return [t.lower() for t in re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+", str(c))]


def norm(c) -> str:
    return re.sub(r"[^a-z0-9]", "", str(c).lower())


POS_T = {"ad", "ads", "advert", "adverts", "complaint", "complaints", "ticket", "tickets", "late", "failed", "fail",
         "issue", "issues", "cancel", "cancelled", "refund", "refunds", "return", "returns", "decline", "skip", "skips",
         "skipped", "inactive", "overdue", "dispute", "downgrade", "since", "lapse", "abandon", "abandoned", "error",
         "errors", "support", "due"}
NEG_P = ("listen", "watch", "song", "track", "movie", "show", "episode", "login", "session", "open", "order", "purchase",
         "device", "tenure", "month", "activity", "usage", "visit", "stream", "play", "spend", "engage", "playlist",
         "download", "cart", "review", "hour", "minute", "duration", "frequency", "profile", "subscri")


def infer_sign(name: str) -> int:
    t = toks(name)
    if any(x in POS_T for x in t):
        return 1
    if any(x.startswith(NEG_P) for x in t):
        return -1
    return 0


DOMAINS = {
    "music_streaming": {"listen", "song", "songs", "track", "playlist", "ads", "ad", "music", "artist"},
    "video_streaming": {"movie", "movies", "show", "episode", "watch", "device", "devices", "profile", "series"},
    "e_commerce": {"order", "orders", "cart", "purchase", "basket", "returns", "shipping", "delivery"},
    "telecom/saas": {"tenure", "charges", "data", "calls", "sms", "contract", "payment", "logins", "login"},
}


def detect_domain(cols) -> str:
    bag = {t for c in cols for t in toks(c)}
    sc = {d: len(bag & k) for d, k in DOMAINS.items()}
    d = max(sc, key=sc.get)
    return d if sc[d] > 0 else "generic_subscription"


LABEL_T = {"churn", "churned", "exited", "attrition", "cancelled", "canceled", "left", "target", "label"}
PLAN_T = {"plan", "subscription", "tier", "membership", "package", "contract"}
REV_T = {"monthly", "charges", "charge", "mrr", "arpu", "revenue", "fee", "price", "amount", "spend", "value"}
BIN = {"1": 1, "1.0": 1, "yes": 1, "true": 1, "y": 1, "churned": 1, "left": 1, "cancelled": 1, "canceled": 1,
       "0": 0, "0.0": 0, "no": 0, "false": 0, "n": 0, "active": 0, "stayed": 0}
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PHONE_RE = re.compile(r"^\+?[0-9][0-9\- ]{7,14}$")
ROLES = {"id", "label", "plan", "revenue", "email", "phone", "consent", "name", "feature", "drop"}
CONTACT_ROLES = ("email", "name", "phone", "consent")


def _email_share(s: pd.Series) -> float:
    v = s.dropna().astype(str).str.strip()
    v = v[v != ""]
    return float(v.str.match(EMAIL_RE).mean()) if len(v) else 0.0


def detect_roles(df: pd.DataFrame) -> dict[str, str]:
    roles: dict[str, str] = {}
    n = max(len(df), 1)
    for c in df.columns:
        t, s = set(toks(c)), df[c]
        nu = s.nunique(dropna=True)
        low = str(c).lower().strip()
        is_text = not pd.api.types.is_numeric_dtype(s) and not pd.api.types.is_bool_dtype(s)
        if t & {"email", "mail", "emailaddress"} or (is_text and _email_share(s) >= 0.5):
            roles[c] = "email"
        elif t & {"phone", "mobile", "msisdn"}:
            roles[c] = "phone"
        elif t & {"consent", "optin", "opt", "subscribed"} and nu <= 4:
            roles[c] = "consent"
        elif t & LABEL_T and nu <= 3:
            roles[c] = "label"
        elif (low == "id" or t & {"id", "uuid"} or (low.endswith("id") and low[:-2] in {"customer", "user", "cust", "client", "account", "member", "subscriber"})) and nu > .9 * n:
            roles[c] = "id"
        elif t & {"name", "fullname", "firstname", "lastname"} and not (t & PLAN_T) and is_text and nu > .5 * n:
            roles[c] = "name"
        elif t & PLAN_T and nu <= 20:
            roles[c] = "plan"
        elif t & REV_T and pd.api.types.is_numeric_dtype(s) and not pd.api.types.is_bool_dtype(s):
            roles[c] = "revenue"
        else:
            roles[c] = "feature"
    return roles


def find_col(df: pd.DataFrame, name: Optional[str]) -> Optional[str]:
    """Match a column by exact name, then case/punctuation-insensitive."""
    if not name:
        return None
    if name in df.columns:
        return name
    m = {norm(c): c for c in df.columns}
    return m.get(norm(name))


def parse_label(s: pd.Series) -> pd.Series:
    return s.astype(str).str.strip().str.lower().map(BIN)


def _to_dt(s: pd.Series) -> pd.Series:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return pd.to_datetime(s, errors="coerce")


# --------------------------------------------------------------------- fit
def fit_spec(df: pd.DataFrame, roles: dict[str, str], dirs: dict[str, int], domain: str, log: list[str]):
    """Learn the feature spec from a labelled/unlabelled training frame.

    Returns (spec, X, y, id_values).
    """
    by = lambda r: [c for c, v in roles.items() if v == r and c in df.columns]
    idc = by("id")[:1]
    if idc:
        df = df.drop_duplicates(idc[0]).reset_index(drop=True)
        ids = df[idc[0]].astype(str).values
    else:
        df = df.reset_index(drop=True)
        ids = np.array([f"row{i}" for i in range(len(df))])
        log.append("No ID column found: generated row IDs")
    if len(df) < 5:
        raise ValidationError("Need at least 5 customer rows.")

    y = None
    labc = by("label")[:1]
    if labc:
        y = parse_label(df[labc[0]])
        if y.notna().sum() == 0:
            y = None
            labc = []
            log.append("Label column values not recognised as binary; using cold-start rules")

    skip = set(idc + labc + by("email") + by("phone") + by("consent") + by("name") + by("drop"))
    feat: dict[str, pd.Series] = {}
    numeric, boolean, cats, dates, dropped = {}, [], {}, {}, []
    for c in df.columns:
        if c in skip:
            continue
        s = df[c]
        if pd.api.types.is_bool_dtype(s):
            feat[c] = s.astype(float); boolean.append(c); continue
        if not pd.api.types.is_numeric_dtype(s):
            num = pd.to_numeric(s, errors="coerce")
            if num.notna().mean() > .9:
                s = num
            else:
                dt = _to_dt(s)
                if dt.notna().mean() > .9:
                    ref = dt.max()
                    feat[c] = (ref - dt).dt.days.astype(float)
                    dates[c] = ref.isoformat()
                    log.append(f"'{c}' converted to days-since")
                    continue
                if s.nunique() <= 20:
                    feat[c] = s.fillna("unknown").astype(str)
                    cats[c] = sorted(feat[c].unique().tolist())
                    continue
                dropped.append(c); continue
        feat[c] = pd.to_numeric(s, errors="coerce").astype(float)
    F = pd.DataFrame(feat)
    miss = int(F.isna().sum().sum())
    for c in F.columns:
        if c not in cats and c not in boolean and c not in dates:
            numeric[c] = float(F[c].median()) if F[c].notna().any() else 0.0
    for c in dates:
        numeric[c] = float(F[c].median()) if F[c].notna().any() else 0.0
    spec = {"roles": {c: r for c, r in roles.items() if r != "feature"},
            "id_col": idc[0] if idc else None, "label_col": labc[0] if labc else None,
            "plan_col": (by("plan") or [None])[0], "revenue_col": (by("revenue") or [None])[0],
            "email_col": (by("email") or [None])[0], "name_col": (by("name") or [None])[0],
            "phone_col": (by("phone") or [None])[0], "consent_col": (by("consent") or [None])[0],
            "numeric": numeric, "boolean": boolean, "categorical": cats, "dates": dates,
            "domain": domain, "dirs": dirs, "feature_names": [], "signs": {}, "dropped": dropped, "train_missing": miss}
    X, _ = apply_spec(spec, df, _build=True)
    if y is not None:  # label-leakage guard
        m = y.notna()
        for c in list(X.columns):
            if X.loc[m, c].std() > 0 and abs(np.corrcoef(X.loc[m, c], y[m])[0, 1]) > .97:
                log.append(f"Dropped '{c}': near-perfect correlation with the label (possible leakage)")
                X = X.drop(columns=c)
    X = X.loc[:, X.nunique() > 1]
    if X.shape[1] == 0:
        raise ValidationError("No usable feature columns found.")
    spec["feature_names"] = list(X.columns)
    spec["signs"] = {c: dirs.get(c, infer_sign(c)) for c in X.columns if "=" not in c}
    if dropped:
        log.append(f"Dropped high-cardinality text columns (likely names/PII): {dropped}")
    return spec, X[spec["feature_names"]], y, ids, df


# ------------------------------------------------------------------- apply
def apply_spec(spec: dict, df: pd.DataFrame, _build: bool = False):
    """Turn any CSV into the model's feature matrix using the learned spec."""
    out, rep = {}, {"missing_columns": [], "unseen_levels": {}, "matched": 0}
    cols = list(spec["numeric"]) + list(spec["boolean"]) + list(spec["categorical"])
    cols = list(dict.fromkeys(cols))
    n = len(df)
    for c in cols:
        src = find_col(df, c)
        if src is None:
            rep["missing_columns"].append(c)
            if c in spec["categorical"]:
                out[c] = pd.Series(["unknown"] * n, index=df.index)
            else:
                out[c] = pd.Series([spec["numeric"].get(c, 0.0)] * n, index=df.index, dtype=float)
            continue
        rep["matched"] += 1
        s = df[src]
        if c in spec["categorical"]:
            v = s.fillna("unknown").astype(str)
            unseen = sorted(set(v) - set(spec["categorical"][c]))
            if unseen:
                rep["unseen_levels"][c] = unseen[:5]
            out[c] = v
        elif c in spec["boolean"]:
            out[c] = s.astype(str).str.strip().str.lower().map(BIN).astype(float).fillna(0.0)
        elif c in spec["dates"]:
            ref = pd.Timestamp(spec["dates"][c])
            out[c] = (ref - _to_dt(s)).dt.days.astype(float).fillna(spec["numeric"][c])
        else:
            out[c] = pd.to_numeric(s, errors="coerce").astype(float).fillna(spec["numeric"][c])
    F = pd.DataFrame(out, index=df.index)
    parts = [F[[c for c in F.columns if c not in spec["categorical"]]]]
    for c, levels in spec["categorical"].items():
        for lv in levels:
            parts.append(pd.DataFrame({f"{c}={lv}": (F[c] == lv).astype(float)}, index=df.index))
    X = pd.concat(parts, axis=1)
    if not _build:
        for name in spec["feature_names"]:
            if name not in X.columns:
                X[name] = 0.0
        X = X[spec["feature_names"]]
        if cols and rep["matched"] / len(cols) < .5:
            raise ValidationError(
                f"Only {rep['matched']} of {len(cols)} model columns were found in this file. "
                f"Missing: {rep['missing_columns'][:8]}. Upload data with the same fields used for training.")
    return X, rep


def side_columns(spec: dict, df: pd.DataFrame):
    """ids, plan, revenue and contact details for a frame (using spec first, then detection)."""
    det = detect_roles(df)
    pick = lambda key, role: find_col(df, spec.get(key)) or next((c for c, r in det.items() if r == role), None)
    idc, planc, revc = pick("id_col", "id"), pick("plan_col", "plan"), pick("revenue_col", "revenue")
    if idc:
        df = df.drop_duplicates(idc).reset_index(drop=True)
        ids = df[idc].astype(str).values
    else:
        df = df.reset_index(drop=True)
        ids = np.array([f"row{i}" for i in range(len(df))])
    plan = df[planc].astype(str).values if planc else np.array(["-"] * len(df))
    rev = pd.to_numeric(df[revc], errors="coerce").values if revc else None
    contacts = {}
    cc = {k: pick(f"{k}_col", k) for k in CONTACT_ROLES}
    for i, cid in enumerate(ids):
        rec = {}
        for k, col in cc.items():
            v = df.at[i, col] if col else None
            rec[k] = "" if v is None or (not isinstance(v, str) and pd.isna(v)) else str(v).strip()
        contacts[cid] = rec
    return df, ids, plan, rev, revc, contacts, {k: v for k, v in cc.items() if v}


# ------------------------------------------------------------ schema check
def schema_check(spec: dict, df: pd.DataFrame) -> dict:
    """Compare a test file with the schema a model was trained on.

    status: match (every model column present and usable), partial (some missing or unusable, scoring would
    fill training medians) or mismatch (cannot be scored: under half the model columns usable).
    """
    df = df.copy()
    df.columns = [str(c).strip() for c in df.columns]
    cols = list(dict.fromkeys(list(spec["numeric"]) + list(spec["boolean"]) + list(spec["categorical"])))
    missing, type_problems, matched = [], [], {}
    for c in cols:
        src = find_col(df, c)
        if src is None:
            missing.append(c)
            continue
        matched[c] = src
        s = df[src]
        if c in spec["categorical"] or c in spec.get("dates", {}):
            continue
        ok = pd.to_numeric(s, errors="coerce").notna().mean() if c in spec["numeric"] else s.astype(str).str.strip().str.lower().isin(BIN).mean()
        if len(s) and ok < 0.5:
            type_problems.append({"column": c, "found_as": src, "expected": "numbers" if c in spec["numeric"] else "yes/no values"})
    known = set(matched.values()) | {find_col(df, spec.get(k)) for k in
             ("id_col", "plan_col", "revenue_col", "email_col", "name_col", "phone_col", "consent_col", "label_col")}
    extra = [c for c in df.columns if c not in known and c is not None]
    idc = spec.get("id_col")
    id_missing = bool(idc) and find_col(df, idc) is None
    unseen = {}
    try:
        _, rep = apply_spec(spec, df, _build=True)
        unseen = rep["unseen_levels"]
    except Exception:
        pass
    usable = len(cols) - len(missing) - len(type_problems)
    if not cols or usable / len(cols) < .5:
        status = "mismatch"
    elif missing or id_missing or type_problems:
        status = "partial"
    else:
        status = "match"
    bad = len(missing) + len(type_problems)
    msg = {"match": "The file matches the schema the model was trained on.",
           "partial": f"{bad} model column(s) are missing or unusable; scoring would fill them with training medians, which lowers accuracy."
                      + (f" The ID column '{idc}' is also missing, so rows will be numbered." if id_missing else ""),
           "mismatch": f"Only {usable} of {len(cols)} model columns were found and usable. This file does not have the columns the model was trained on."}[status]
    return {"status": status, "message": msg, "rows": int(len(df)), "expected_columns": cols, "missing": missing,
            "type_problems": type_problems, "matched": matched, "found_columns": [str(c) for c in df.columns][:60],
            "id_column": idc, "id_missing": id_missing, "extra_columns": extra[:30], "unseen_levels": unseen}
