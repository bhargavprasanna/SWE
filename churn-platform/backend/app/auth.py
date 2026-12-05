"""Accounts: normal email + password sign-up and login (no Google or other third-party sign-in). Stdlib only (scrypt, HMAC tokens).

Every client (user) owns their own datasets, models, runs, settings and results; see storage.py.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from typing import Optional

from . import mailer, storage
from .settings import data_dir, env, env_bool, env_int, storage_status

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
TOKEN_DAYS = env_int("TOKEN_DAYS", 30)


def admin_emails() -> set:
    return {e.strip().lower() for e in env("ADMIN_EMAILS").split(",") if e.strip()}


def role_for(email: str) -> str:
    """The first account on a server becomes its administrator; ADMIN_EMAILS (optional) can name more."""
    if email in admin_emails():
        return "admin"
    return "admin" if (storage.q1("SELECT COUNT(*) n FROM users") or {"n": 1})["n"] == 0 else "client"


def _active(u: dict) -> dict:
    if u.get("disabled"):
        raise AuthError("This account has been disabled. Contact the administrator.", 403)
    return u


class AuthError(Exception):
    def __init__(self, msg: str, status: int = 400):
        super().__init__(msg)
        self.status = status


# ---------------------------------------------------------------- secrets
def _secret() -> bytes:
    s = env("SECRET_KEY")
    if s:
        return s.encode()
    f = data_dir() / "secret.key"          # generated once; keep DATA_DIR private
    if not f.exists():
        f.write_text(secrets.token_hex(32))
        try:
            os.chmod(f, 0o600)
        except OSError:
            pass
    return f.read_text().strip().encode()


b64 = lambda b: base64.urlsafe_b64encode(b).decode().rstrip("=")
unb64 = lambda s: base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


# -------------------------------------------------------------- passwords
def hash_password(pw: str) -> str:
    salt = os.urandom(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return f"scrypt${b64(salt)}${b64(h)}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        kind, salt, h = stored.split("$")
        if kind != "scrypt":
            return False
        calc = hashlib.scrypt(pw.encode(), salt=unb64(salt), n=2 ** 14, r=8, p=1, dklen=32)
        return hmac.compare_digest(calc, unb64(h))
    except Exception:
        return False


# ----------------------------------------------------------------- tokens
def make_token(uid: str, days: int = None) -> str:
    body = b64(json.dumps({"u": uid, "exp": int(time.time()) + 86400 * (days or TOKEN_DAYS)}).encode())
    sig = b64(hmac.new(_secret(), body.encode(), hashlib.sha256).digest())
    return f"{body}.{sig}"


def read_token(tok: str) -> Optional[str]:
    try:
        body, sig = tok.split(".")
        good = b64(hmac.new(_secret(), body.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, good):
            return None
        d = json.loads(unb64(body))
        return d["u"] if d["exp"] > time.time() else None
    except Exception:
        return None


def user_from_header(header: Optional[str]) -> Optional[dict]:
    if not header or not header.lower().startswith("bearer "):
        return None
    uid = read_token(header[7:].strip())
    return storage.get_user(uid) if uid else None


def public(u: dict) -> dict:
    return {"id": u["id"], "email": u["email"], "name": u["name"] or u["email"].split("@")[0],
            "has_password": bool(u.get("pw")), "role": u.get("role") or "client"}


# --------------------------------------------------------------- throttle
_fails: dict[str, list[float]] = {}


def _throttle(key: str, record_fail: bool = False) -> None:
    now = time.time()
    xs = [t for t in _fails.get(key, []) if now - t < 600]
    if record_fail:
        xs.append(now)
    _fails[key] = xs
    if len(xs) >= 8:
        raise AuthError("Too many failed attempts. Wait 10 minutes and try again.", 429)


# ------------------------------------------------------------ email/password
CODE_TTL, CODE_COOLDOWN = 600, 45
_sends: dict[str, list[float]] = {}


def mail_on() -> bool:
    """Email codes (verify, sign-in, reset) need a working outgoing mail account on the server."""
    return mailer.mode() == "smtp"


def _norm(email: str) -> str:
    email = (email or "").strip().lower()
    if not EMAIL_RE.match(email) or len(email) > 254:
        raise AuthError("Enter a valid email address.")
    return email


def _hash(email: str, purpose: str, code: str) -> str:
    return hmac.new(_secret(), f"{email}|{purpose}|{code}".encode(), hashlib.sha256).hexdigest()


def _issue(email: str, purpose: str) -> str:
    now = time.time()
    xs = [t for t in _sends.get(email, []) if now - t < 3600]
    if len(xs) >= 5:
        raise AuthError("Too many codes were requested. Please try again in an hour.", 429)
    row = storage.q1("SELECT created FROM email_codes WHERE email=? AND purpose=?", (email, purpose))
    if row and now - row["created"] < CODE_COOLDOWN:
        raise AuthError("Please wait a moment before asking for another code.", 429)
    code = f"{secrets.randbelow(10 ** 6):06d}"
    storage.run_sql("INSERT OR REPLACE INTO email_codes(email,purpose,code_hash,expires,attempts,created) VALUES(?,?,?,?,0,?)", (email, purpose, _hash(email, purpose, code), now + CODE_TTL, now))
    _sends[email] = xs + [now]
    return code


def _check(email: str, purpose: str, code: str) -> None:
    row = storage.q1("SELECT * FROM email_codes WHERE email=? AND purpose=?", (email, purpose))
    if not row or row["expires"] < time.time():
        raise AuthError("That code has expired. Ask for a new one.")
    if row["attempts"] >= 5:
        raise AuthError("Too many wrong tries. Ask for a new code.", 429)
    if not hmac.compare_digest(row["code_hash"], _hash(email, purpose, (code or "").strip())):
        storage.run_sql("UPDATE email_codes SET attempts=attempts+1 WHERE email=? AND purpose=?", (email, purpose))
        raise AuthError("That code is not right. Check it and try again.")
    storage.run_sql("DELETE FROM email_codes WHERE email=? AND purpose=?", (email, purpose))


_SUBJECTS = {"verify": "Confirm your email", "reset": "Your password reset code"}


def _send_code(email: str, purpose: str) -> None:
    code = _issue(email, purpose)
    intro = {"verify": "Use this code to confirm your email address", "reset": "Use this code to reset your password"}[purpose]
    try:
        mailer.send_one(email, _SUBJECTS[purpose], f"{intro}:\n\n    {code}\n\nIt works for 10 minutes. If you did not ask for it, you can ignore this email.")
    except Exception:
        storage.run_sql("DELETE FROM email_codes WHERE email=? AND purpose=?", (email, purpose))
        raise AuthError("We could not send the email right now. Please try again in a few minutes.", 503)


def _send_or_reuse(email: str, purpose: str) -> None:
    """Send a code, unless one was sent moments ago (then the person just uses that one)."""
    try:
        _send_code(email, purpose)
    except AuthError as e:
        if not (e.status == 429 and "wait a moment" in str(e)):
            raise


def request_code(email: str, purpose: str) -> dict:
    """Email a one-time code. Answers the same whether or not the address has an account (no account guessing)."""
    email = _norm(email)
    if purpose not in ("reset", "verify"):
        raise AuthError("Unknown request.")
    if not mail_on():
        raise AuthError("Email codes are not switched on for this site yet.", 503)
    u = storage.get_user_by_email(email)
    if not u or u.get("disabled"):
        return {"sent": True}
    _send_code(email, purpose)
    return {"sent": True}


def _signed_in(u: dict) -> dict:
    storage.touch_login(u["id"])
    return {"token": make_token(u["id"]), "user": public(u)}


def verify_email(email: str, code: str) -> dict:
    email = _norm(email)
    _throttle(email)
    try:
        _check(email, "verify", code)
    except AuthError:
        _throttle(email, record_fail=True)
        raise
    u = storage.get_user_by_email(email)
    if not u:
        raise AuthError("That code has expired. Ask for a new one.")
    _active(u)
    storage.run_sql("UPDATE users SET verified=1 WHERE id=?", (u["id"],))
    return _signed_in(storage.get_user(u["id"]))


def reset_password(email: str, code: str, password: str) -> dict:
    email = _norm(email)
    if len(password or "") < 8:
        raise AuthError("Password must be at least 8 characters.")
    _throttle(email)
    try:
        _check(email, "reset", code)
    except AuthError:
        _throttle(email, record_fail=True)
        raise
    u = storage.get_user_by_email(email)
    if not u:
        raise AuthError("That code has expired. Ask for a new one.")
    _active(u)
    storage.run_sql("UPDATE users SET pw=?, verified=1 WHERE id=?", (hash_password(password), u["id"]))
    return _signed_in(storage.get_user(u["id"]))


def signup(email: str, password: str, name: str = "") -> dict:
    email = (email or "").strip().lower()
    if not EMAIL_RE.match(email) or len(email) > 254:
        raise AuthError("Enter a valid email address.")
    if len(password or "") < 8:
        raise AuthError("Password must be at least 8 characters.")
    if len(password) > 200:
        raise AuthError("Password is too long.")
    existing = storage.get_user_by_email(email)
    if existing and mail_on() and not existing["verified"] and existing["pw"]:        # unfinished sign-up: let them start again
        storage.run_sql("UPDATE users SET pw=?, name=? WHERE id=?", (hash_password(password), (name or "").strip()[:80], existing["id"]))
        _send_or_reuse(email, "verify")
        return {"verify_required": True, "email": email}
    if not existing and not env_bool("ALLOW_SIGNUP", True):
        raise AuthError("New sign-ups are disabled on this server. Ask the administrator for an account.", 403)
    if existing:
        raise AuthError("An account with this email already exists. Sign in instead.", 409)
    if mail_on():                                                  # confirm the inbox belongs to them before the account works
        storage.create_user(email, (name or "").strip()[:80], hash_password(password), role=role_for(email), verified=0)
        _send_code(email, "verify")
        return {"verify_required": True, "email": email}
    u = storage.create_user(email, (name or "").strip()[:80], hash_password(password), role=role_for(email))
    return {"token": make_token(u["id"]), "user": public(u)}


def login(email: str, password: str) -> dict:
    email = (email or "").strip().lower()
    _throttle(email)
    u = storage.get_user_by_email(email)
    if u and not u["pw"]:
        raise AuthError("This account has no password yet. Use \"Forgot password\" to choose one.", 400)
    if not u or not verify_password(password or "", u["pw"]):
        _throttle(email, record_fail=True)
        hint = (" If you registered before, this server may have been reset: its storage is temporary, so accounts are erased on restart."
                if not u and not storage_status()["persistent"] else "")
        raise AuthError("Wrong email or password." + hint, 401)
    _active(u)
    if mail_on() and not u["verified"]:
        _send_or_reuse(email, "verify")
        return {"verify_required": True, "email": email}
    if role_for(email) == "admin" and u["role"] != "admin":
        storage.touch_login(u["id"], role="admin")
        u = storage.get_user(u["id"])
    storage.touch_login(u["id"])
    return {"token": make_token(u["id"]), "user": public(u)}
