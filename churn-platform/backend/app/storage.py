"""SQLite persistence (stdlib only). Jobs, models and results survive restarts.

Contact details (email / name / phone) live in their own table and are never
returned by the public API except in masked form.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterable, Optional

from .settings import DEFAULT_CONFIG, data_dir, env

_local = threading.local()
_init_lock = threading.Lock()
_ready_for: Optional[str] = None


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def db_path() -> str:
    return env("DATABASE_PATH", str(data_dir() / "churn.db"))


SCHEMA = """
CREATE TABLE IF NOT EXISTS datasets(id TEXT PRIMARY KEY, name TEXT, source TEXT, created TEXT, rows INTEGER, columns TEXT, profile TEXT, path TEXT, owner TEXT, purpose TEXT DEFAULT 'train');
CREATE TABLE IF NOT EXISTS models(id TEXT PRIMARY KEY, name TEXT, created TEXT, dataset_id TEXT, mode TEXT, metrics TEXT, summary TEXT, path TEXT, active INTEGER DEFAULT 0, owner TEXT);
CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, kind TEXT, state TEXT, created TEXT, finished TEXT, reason TEXT, dataset_id TEXT, model_id TEXT, parent_id TEXT, steps TEXT, audit TEXT, result TEXT, owner TEXT);
CREATE TABLE IF NOT EXISTS assessments(run_id TEXT, customer_id TEXT, plan TEXT, score REAL, level TEXT, factors TEXT, revenue REAL, clv_band TEXT, PRIMARY KEY(run_id, customer_id));
CREATE TABLE IF NOT EXISTS contacts(run_id TEXT, customer_id TEXT, email TEXT, name TEXT, phone TEXT, consent TEXT, PRIMARY KEY(run_id, customer_id));
CREATE TABLE IF NOT EXISTS offers(run_id TEXT, customer_id TEXT, offer_type TEXT, incentive_pct REAL, plan_tier TEXT, cost REAL, rationale TEXT, subject TEXT, body TEXT, status TEXT, approval_id TEXT, approver TEXT, PRIMARY KEY(run_id, customer_id));
CREATE TABLE IF NOT EXISTS deliveries(run_id TEXT, customer_id TEXT, status TEXT, channel TEXT, ts TEXT, detail TEXT, PRIMARY KEY(run_id, customer_id));
CREATE TABLE IF NOT EXISTS config(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY, email TEXT UNIQUE NOT NULL, name TEXT, pw TEXT, google_sub TEXT, created TEXT, last_login TEXT, role TEXT DEFAULT 'client', disabled INTEGER DEFAULT 0, verified INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS email_codes(email TEXT, purpose TEXT, code_hash TEXT, expires REAL, attempts INTEGER DEFAULT 0, created REAL, PRIMARY KEY(email, purpose));
CREATE TABLE IF NOT EXISTS crm_connections(owner TEXT PRIMARY KEY, kind TEXT, url TEXT, secret TEXT, created TEXT);
CREATE TABLE IF NOT EXISTS crm_pushes(id TEXT PRIMARY KEY, run_id TEXT, owner TEXT, status TEXT, attempts INTEGER, records INTEGER, detail TEXT, created TEXT, finished TEXT);
CREATE TABLE IF NOT EXISTS user_config(owner TEXT, key TEXT, value TEXT, PRIMARY KEY(owner, key));
CREATE INDEX IF NOT EXISTS ix_ds_owner ON datasets(owner);
CREATE INDEX IF NOT EXISTS ix_model_owner ON models(owner);
CREATE INDEX IF NOT EXISTS ix_run_owner ON runs(owner);
CREATE INDEX IF NOT EXISTS ix_assess_level ON assessments(run_id, level);
"""


def conn() -> sqlite3.Connection:
    global _ready_for
    path = db_path()
    c = getattr(_local, "c", None)
    if c is None or getattr(_local, "path", None) != path:
        c = sqlite3.connect(path, timeout=30)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA busy_timeout=30000")
        _local.c, _local.path = c, path
    if _ready_for != path:
        with _init_lock:
            for t, col, ddl in (("users", "verified", "INTEGER DEFAULT 1"), ("users", "role", "TEXT DEFAULT 'client'"), ("users", "disabled", "INTEGER DEFAULT 0"), ("datasets", "owner", "TEXT"), ("datasets", "purpose", "TEXT DEFAULT 'train'"), ("models", "owner", "TEXT"), ("runs", "owner", "TEXT")):
                have = [r[1] for r in c.execute(f"PRAGMA table_info({t})").fetchall()]
                if have and col not in have:           # v2 database: add the column (old rows have no owner and stay invisible)
                    c.execute(f"ALTER TABLE {t} ADD COLUMN {col} {ddl}")
            c.executescript(SCHEMA)
            c.commit()
            _ready_for = path
    return c


@contextmanager
def tx():
    c = conn()
    try:
        yield c
        c.commit()
    except Exception:
        c.rollback()
        raise


def q(sql: str, args: Iterable[Any] = ()) -> list[dict]:
    return [dict(r) for r in conn().execute(sql, tuple(args)).fetchall()]


def q1(sql: str, args: Iterable[Any] = ()) -> Optional[dict]:
    r = conn().execute(sql, tuple(args)).fetchone()
    return dict(r) if r else None


def run_sql(sql: str, args: Iterable[Any] = ()) -> None:
    with tx() as c:
        c.execute(sql, tuple(args))


def many(sql: str, rows: list[tuple]) -> None:
    with tx() as c:
        c.executemany(sql, rows)


def J(v: Any) -> str:
    return json.dumps(v, default=str)


def L(s: Optional[str], default: Any = None) -> Any:
    if s is None or s == "":
        return default
    try:
        return json.loads(s)
    except Exception:
        return default


# ---- runtime config (one set of settings per user) ----------------------
def get_config(owner: str) -> dict:
    cfg = dict(DEFAULT_CONFIG)
    for r in q("SELECT key, value FROM user_config WHERE owner=?", (owner,)):
        if r["key"] in cfg:
            cfg[r["key"]] = type(DEFAULT_CONFIG[r["key"]])(float(r["value"]))
    return cfg


def set_config(owner: str, updates: dict) -> dict:
    cfg = get_config(owner)
    for k, v in updates.items():
        if k not in DEFAULT_CONFIG:
            continue
        try:
            cfg[k] = type(DEFAULT_CONFIG[k])(float(v))
        except (TypeError, ValueError):
            raise ValueError(f"'{k}' must be a number")
    for k in ("high_threshold", "medium_threshold", "alert_threshold", "drift_threshold"):
        if not 0 < cfg[k] < 1:
            raise ValueError(f"'{k}' must be between 0 and 1")
    if cfg["medium_threshold"] >= cfg["high_threshold"]:
        raise ValueError("medium_threshold must be lower than high_threshold")
    if not 0 <= cfg["max_retries"] <= 6:
        raise ValueError("max_retries must be between 0 and 6")
    if not 1 <= cfg["email_batch_limit"] <= 5000:
        raise ValueError("email_batch_limit must be between 1 and 5000")
    for k in ("auto_offers", "auto_retrain", "crm_auto_push"):
        if cfg[k] not in (0, 1):
            raise ValueError(f"'{k}' must be 0 (off) or 1 (on)")
    if not 0 <= cfg["retrain_days"] <= 365:
        raise ValueError("retrain_days must be between 0 and 365")
    with tx() as c:
        for k, v in cfg.items():
            c.execute("INSERT INTO user_config(owner,key,value) VALUES(?,?,?) ON CONFLICT(owner,key) DO UPDATE SET value=excluded.value", (owner, k, str(v)))
    return cfg


# ---- accounts ---------------------------------------------------------------
USER_COLS = "id,email,name,pw,created,last_login,role,disabled"      # `email` holds the username (kept for older databases)
USERS_DDL = ("CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY, email TEXT UNIQUE NOT NULL, name TEXT, pw TEXT, created TEXT, "
             "last_login TEXT, role TEXT DEFAULT 'client', disabled INTEGER DEFAULT 0)")
_pg_ready = False


def external_db() -> Optional[str]:
    """DATABASE_URL of a free external Postgres. Accounts stored there survive restarts on hosts that erase their own disk."""
    from .settings import env
    url = env("DATABASE_URL").strip()
    return url if url.startswith(("postgres://", "postgresql://")) else None


def _acct(sql: str, args=(), fetch: str = "none"):
    """Run SQL against the ACCOUNTS database: the external Postgres when DATABASE_URL is set, otherwise the local SQLite file."""
    url = external_db()
    if not url:
        if fetch == "all":
            return q(sql, args)
        if fetch == "one":
            return q1(sql, args)
        run_sql(sql, args)
        return None
    global _pg_ready
    import psycopg
    from psycopg.rows import dict_row
    with psycopg.connect(url, autocommit=True, row_factory=dict_row, connect_timeout=10) as c:
        if not _pg_ready:
            c.execute(USERS_DDL)
            _pg_ready = True
        cur = c.execute(sql.replace("?", "%s"), tuple(args))
        if fetch == "all":
            return [dict(r) for r in cur.fetchall()]
        if fetch == "one":
            r = cur.fetchone()
            return dict(r) if r else None
    return None


def get_user(uid: str) -> Optional[dict]:
    return _acct(f"SELECT {USER_COLS} FROM users WHERE id=?", (uid,), "one")


def get_user_by_name(username: str) -> Optional[dict]:
    return _acct(f"SELECT {USER_COLS} FROM users WHERE email=?", (username,), "one")


get_user_by_email = get_user_by_name          # older name, still used by tests and scripts


def create_user(username: str, name: str, pw_hash: str, role: str = "client") -> dict:
    uid = new_id("usr")
    _acct("INSERT INTO users(id,email,name,pw,created,last_login,role,disabled) VALUES(?,?,?,?,?,?,?,0)", (uid, username, name, pw_hash, now(), now(), role))
    return get_user(uid)


def set_user(uid: str, **fields) -> None:
    ok = {"pw", "role", "disabled", "name", "last_login"}
    fields = {k: v for k, v in fields.items() if k in ok}
    if fields:
        _acct(f"UPDATE users SET {', '.join(k + '=?' for k in fields)} WHERE id=?", (*fields.values(), uid))


def touch_login(uid: str, **kw) -> None:
    set_user(uid, last_login=now(), **kw)


def list_users() -> list:
    """Admin overview: account facts and usage counts only, never customer data."""
    users = _acct(f"SELECT {USER_COLS} FROM users ORDER BY created", fetch="all")
    counts = {t: {r["owner"]: r["n"] for r in q(f"SELECT owner, COUNT(*) n FROM {t} GROUP BY owner")} for t in ("datasets", "models", "runs")}
    return [{**u, **{t: counts[t].get(u["id"], 0) for t in counts}} for u in users]


def delete_user_data(uid: str) -> None:
    """Remove a user and everything they own (datasets, models, runs, results, settings, files)."""
    import os
    paths = [r["path"] for r in q("SELECT path FROM datasets WHERE owner=?", (uid,))] + [r["path"] for r in q("SELECT path FROM models WHERE owner=?", (uid,))]
    rids = [r["id"] for r in q("SELECT id FROM runs WHERE owner=?", (uid,))]
    with tx() as c:
        for i in range(0, len(rids), 500):
            chunk = rids[i:i + 500]; ph = ",".join("?" * len(chunk))
            for t in ("assessments", "contacts", "offers", "deliveries"):
                c.execute(f"DELETE FROM {t} WHERE run_id IN ({ph})", chunk)
        for t in ("crm_pushes", "crm_connections", "runs", "datasets", "models", "user_config"):
            c.execute(f"DELETE FROM {t} WHERE owner=?", (uid,))
    for p in paths:
        try:
            os.remove(p)
        except OSError:
            pass
    _acct("DELETE FROM users WHERE id=?", (uid,))


# ---- runs -----------------------------------------------------------------
def create_run(kind: str, owner: str, dataset_id: str = None, model_id: str = None, parent_id: str = None) -> dict:
    rid = new_id(kind[:3])
    run_sql("INSERT INTO runs(id,kind,state,created,dataset_id,model_id,parent_id,steps,audit,result,owner) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (rid, kind, "Queued", now(), dataset_id, model_id, parent_id, "[]", "[]", "{}", owner))
    return get_run(rid)


def get_run(rid: str, owner: str = None) -> Optional[dict]:
    """owner=None is for trusted internal workflow code; API handlers always pass the signed-in user."""
    r = q1("SELECT * FROM runs WHERE id=?", (rid,)) if owner is None else q1("SELECT * FROM runs WHERE id=? AND owner=?", (rid, owner))
    if not r:
        return None
    r["steps"], r["audit"], r["result"] = L(r["steps"], []), L(r["audit"], []), L(r["result"], {})
    return r


def update_run(rid: str, **kw) -> None:
    sets, vals = [], []
    for k, v in kw.items():
        sets.append(f"{k}=?")
        vals.append(J(v) if k in ("steps", "audit", "result") else v)
    run_sql(f"UPDATE runs SET {', '.join(sets)} WHERE id=?", (*vals, rid))


def audit(rid: str, event: str, **kw) -> None:
    with tx() as c:
        row = c.execute("SELECT audit FROM runs WHERE id=?", (rid,)).fetchone()
        a = L(row["audit"], []) if row else []
        a.append({"ts": now(), "event": event, **kw})
        c.execute("UPDATE runs SET audit=? WHERE id=?", (J(a), rid))


def step(rid: str, agent: str, status: str, detail: str = "") -> None:
    """Record live per-agent progress for the UI."""
    with tx() as c:
        row = c.execute("SELECT steps FROM runs WHERE id=?", (rid,)).fetchone()
        s = [x for x in L(row["steps"], []) if x["agent"] != agent] if row else []
        s.append({"agent": agent, "status": status, "detail": detail, "ts": now()})
        c.execute("UPDATE runs SET steps=? WHERE id=?", (J(s), rid))
