"""Accounts: a username and a password. Users are stored by the server (see storage.py); no email is involved.

Stdlib only (scrypt password hashes, HMAC-signed expiring tokens). Every client owns their own data.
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

from . import storage
from .settings import data_dir, env, env_bool, env_int

USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9._@+\-]{2,39}$")
TOKEN_DAYS = env_int("TOKEN_DAYS", 90)


class AuthError(Exception):
    def __init__(self, msg: str, status: int = 400):
        super().__init__(msg)
        self.status = status


def admin_users() -> set:
    return {e.strip().lower() for e in (env("ADMIN_USERS") or env("ADMIN_EMAILS")).split(",") if e.strip()}


def role_for(username: str) -> str:
    return "admin" if username in admin_users() else "client"


def _active(u: dict) -> dict:
    if u.get("disabled"):
        raise AuthError("This account has been paused. Contact the administrator.", 403)
    return u


def _secret() -> bytes:
    s = env("SECRET_KEY")
    if s:
        return s.encode()
    f = data_dir() / "secret.key"          # generated once; set SECRET_KEY so sign-ins survive a server that loses its files
    if not f.exists():
        f.write_text(secrets.token_hex(32))
        try:
            os.chmod(f, 0o600)
        except OSError:
            pass
    return f.read_text().strip().encode()


b64 = lambda b: base64.urlsafe_b64encode(b).decode().rstrip("=")
unb64 = lambda s: base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def hash_password(pw: str) -> str:
    salt = os.urandom(16)
    return f"scrypt${b64(salt)}${b64(hashlib.scrypt(pw.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32))}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        kind, salt, h = stored.split("$")
        if kind != "scrypt":
            return False
        return hmac.compare_digest(hashlib.scrypt(pw.encode(), salt=unb64(salt), n=2 ** 14, r=8, p=1, dklen=32), unb64(h))
    except Exception:
        return False


def make_token(uid: str, days: int = None) -> str:
    body = b64(json.dumps({"u": uid, "exp": int(time.time()) + 86400 * (days or TOKEN_DAYS)}).encode())
    return f"{body}.{b64(hmac.new(_secret(), body.encode(), hashlib.sha256).digest())}"


def read_token(tok: str) -> Optional[str]:
    try:
        body, sig = tok.split(".")
        if not hmac.compare_digest(sig, b64(hmac.new(_secret(), body.encode(), hashlib.sha256).digest())):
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
    return {"id": u["id"], "username": u["email"], "name": u["name"] or u["email"], "role": u.get("role") or "client"}


_fails: dict[str, list[float]] = {}


def _throttle(key: str, record_fail: bool = False) -> None:
    now = time.time()
    xs = [t for t in _fails.get(key, []) if now - t < 600]
    if record_fail:
        xs.append(now)
    _fails[key] = xs
    if len(xs) >= 8:
        raise AuthError("Too many failed attempts. Wait 10 minutes and try again.", 429)


def norm_username(username: str) -> str:
    username = (username or "").strip().lower()
    if not USERNAME_RE.match(username):
        raise AuthError("Choose a username of 3 to 40 characters: letters, numbers and . _ - @ (no spaces).")
    return username


def _check_password(pw: str) -> None:
    if len(pw or "") < 8:
        raise AuthError("Password must be at least 8 characters.")
    if len(pw) > 200:
        raise AuthError("Password is too long.")


def _signed_in(u: dict) -> dict:
    storage.touch_login(u["id"])
    return {"token": make_token(u["id"]), "user": public(u)}


def signup(username: str, password: str, name: str = "") -> dict:
    username = norm_username(username)
    _check_password(password)
    if storage.get_user_by_name(username):
        raise AuthError("That username is already taken. Choose another, or sign in.", 409)
    if not env_bool("ALLOW_SIGNUP", True):
        raise AuthError("New sign-ups are switched off on this site. Ask the administrator for an account.", 403)
    try:
        u = storage.create_user(username, (name or "").strip()[:80], hash_password(password), role=role_for(username))
    except Exception:                                   # two people picking the same name at the same moment
        if storage.get_user_by_name(username):
            raise AuthError("That username is already taken. Choose another, or sign in.", 409)
        raise
    return _signed_in(u)


def login(username: str, password: str) -> dict:
    username = (username or "").strip().lower()
    _throttle(username)
    u = storage.get_user_by_name(username)
    if not u or not u["pw"] or not verify_password(password or "", u["pw"]):
        _throttle(username, record_fail=True)
        raise AuthError("Wrong username or password.", 401)
    _active(u)
    if role_for(username) == "admin" and u["role"] != "admin":
        storage.set_user(u["id"], role="admin")
        u = storage.get_user(u["id"])
    return _signed_in(u)


def change_password(u: dict, current: str, new: str) -> dict:
    _check_password(new)
    _throttle(u["email"])
    if not verify_password(current or "", u["pw"]):
        _throttle(u["email"], record_fail=True)
        raise AuthError("Your current password is not right.", 401)
    storage.set_user(u["id"], pw=hash_password(new))
    return {"changed": True}


def admin_set_password(uid: str, new: str) -> dict:
    """The administrator chooses a new password for someone who forgot theirs (there is no email reset)."""
    _check_password(new)
    if not storage.get_user(uid):
        raise AuthError("User not found.", 404)
    storage.set_user(uid, pw=hash_password(new))
    return {"changed": True}
