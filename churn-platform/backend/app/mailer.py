"""Outgoing email (SMTP) with a safe dry-run mode.

Only the SMTP password is secret: set SMTP_PASSWORD (plus SMTP_USER, the sending address) and the host
defaults to Gmail (smtp.gmail.com, STARTTLS 587). Without a password every message is written to
data/outbox/*.eml instead, so nothing leaves the machine.
"""
from __future__ import annotations

import re
import smtplib
import socket
import ssl
import time
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path

from .errors import EmailError, TransientError
from .features import EMAIL_RE
from .settings import data_dir, env, env_bool, env_int


def host() -> str:
    return env("SMTP_HOST", "smtp.gmail.com")


def sender() -> str:
    return env("SMTP_FROM") or env("SMTP_USER")


def mode() -> str:
    return "smtp" if env("SMTP_PASSWORD") and sender() else "dry_run"


def status() -> dict:
    return {"mode": mode(), "host": host() if mode() == "smtp" else None, "port": env_int("SMTP_PORT", 587),
            "from": sender() or None, "tls": env("SMTP_SECURITY", "starttls"),
            "company": env("COMPANY_NAME", "Our team"),
            "note": "Emails are saved to data/outbox instead of being sent." if mode() == "dry_run"
                    else "SMTP configured: account emails and emails to yourself are really sent."}


def footer() -> str:
    unsub = env("EMAIL_UNSUBSCRIBE_URL")
    line = f"To stop receiving these messages, visit {unsub}" if unsub else "To stop receiving these messages, reply STOP to this email."
    return f"\n\n--\n{env('COMPANY_NAME', 'Our team')}\n{line}"


def _build(to: str, subject: str, body: str) -> EmailMessage:
    if not EMAIL_RE.match(to or ""):
        raise EmailError("invalid recipient address")
    if re.search(r"[\r\n]", to + subject):
        raise EmailError("header injection blocked")
    m = EmailMessage()
    m["From"] = sender() or "churn-platform@localhost"
    m["To"] = to
    m["Subject"] = subject
    m["Date"] = formatdate(localtime=True)
    m["Message-ID"] = make_msgid()
    unsub = env("EMAIL_UNSUBSCRIBE_URL")
    m["List-Unsubscribe"] = f"<{unsub}>" if unsub else f"<mailto:{sender() or 'unsubscribe@localhost'}?subject=STOP>"
    m.set_content(body)
    return m


class Mailer:
    """One SMTP connection reused for a batch; reconnects if the server drops it."""

    def __init__(self):
        self.server = None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    def close(self):
        if self.server:
            try:
                self.server.quit()
            except Exception:
                pass
            self.server = None

    def _connect(self):
        host_, port = host(), env_int("SMTP_PORT", 587)
        sec = env("SMTP_SECURITY", "starttls").lower()
        ctx = ssl.create_default_context()
        try:
            srv = smtplib.SMTP_SSL(host_, port, timeout=20, context=ctx) if sec == "ssl" else smtplib.SMTP(host_, port, timeout=20)
            srv.ehlo()
            if sec == "starttls":
                srv.starttls(context=ctx)
                srv.ehlo()
            srv.login(env("SMTP_USER") or sender(), env("SMTP_PASSWORD").replace(" ", ""))
        except smtplib.SMTPAuthenticationError as e:
            raise EmailError(f"SMTP login rejected: {e.smtp_code}") from e
        except (smtplib.SMTPException, OSError, socket.timeout) as e:
            raise TransientError(f"cannot reach SMTP server: {e}") from e
        self.server = srv

    def send(self, to: str, subject: str, body: str) -> dict:
        msg = _build(to, subject, body)
        if mode() == "dry_run":
            out = data_dir() / "outbox"
            out.mkdir(exist_ok=True)
            fn = out / f"{int(time.time()*1000)}_{re.sub(r'[^a-z0-9]', '_', to.lower())[:40]}.eml"
            fn.write_bytes(bytes(msg))
            return {"mode": "dry_run", "file": fn.name}
        for attempt in (1, 2):
            if self.server is None:
                self._connect()
            try:
                self.server.send_message(msg)
                time.sleep(env_int("EMAIL_DELAY_MS", 200) / 1000)
                return {"mode": "smtp"}
            except smtplib.SMTPRecipientsRefused as e:
                raise EmailError(f"recipient refused: {list(e.recipients.values())[0][0]}") from e
            except smtplib.SMTPResponseException as e:
                if 400 <= e.smtp_code < 500:
                    raise TransientError(f"server busy ({e.smtp_code})") from e
                raise EmailError(f"rejected ({e.smtp_code})") from e
            except (smtplib.SMTPServerDisconnected, OSError, socket.timeout) as e:
                self.close()
                if attempt == 2:
                    raise TransientError(f"connection lost: {e}") from e
        raise TransientError("send failed")


def send_one(to: str, subject: str, body: str) -> dict:
    with Mailer() as m:
        return m.send(to, subject, body)
