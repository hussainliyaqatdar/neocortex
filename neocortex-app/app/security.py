"""Passwords, sessions, secret encryption, login throttling."""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import delete, insert, select

from . import appdb
from .config import ROOT, settings

# ---------------------------------------------------------------- passwords (scrypt, stdlib)
_N, _R, _P = 2 ** 14, 8, 1


def hash_password(pw: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(pw.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    return f"scrypt${_N}${_R}${_P}${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def verify_password(pw: str, stored: str | None) -> bool:
    if not stored:
        return False
    try:
        _, n, r, p, salt, dk = stored.split("$")
        calc = hashlib.scrypt(pw.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p), dklen=32)
        return hmac.compare_digest(calc, base64.b64decode(dk))
    except (ValueError, TypeError):
        return False


def password_problem(pw: str) -> str | None:
    if len(pw) < 10:
        return "Use at least 10 characters."
    if pw.lower() == pw or pw.upper() == pw or not any(ch.isdigit() for ch in pw):
        return "Mix upper and lower case letters and add a number."
    return None


# ---------------------------------------------------------------- sessions
def _h(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_session(user_id: str) -> str:
    token = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    with appdb.engine().begin() as c:
        c.execute(delete(appdb.sessions).where(appdb.sessions.c.expires_at < now))
        c.execute(insert(appdb.sessions).values(
            token_hash=_h(token), user_id=user_id, created_at=now,
            expires_at=now + timedelta(hours=settings.session_ttl_h)))
    return token


def user_for_token(token: str | None) -> dict | None:
    if not token:
        return None
    with appdb.engine().connect() as c:
        s = c.execute(select(appdb.sessions).where(appdb.sessions.c.token_hash == _h(token))).first()
    if not s:
        return None
    exp = s.expires_at if s.expires_at.tzinfo else s.expires_at.replace(tzinfo=timezone.utc)
    if exp < datetime.now(timezone.utc):
        return None
    u = appdb.get_one(appdb.users, id=s.user_id)
    return u if u and u["status"] == "active" else None


def end_session(token: str | None) -> None:
    if token:
        with appdb.engine().begin() as c:
            c.execute(delete(appdb.sessions).where(appdb.sessions.c.token_hash == _h(token)))


def end_all_sessions(user_id: str) -> None:
    with appdb.engine().begin() as c:
        c.execute(delete(appdb.sessions).where(appdb.sessions.c.user_id == user_id))


# ---------------------------------------------------------------- login throttling (per process)
_fails: dict[str, list[float]] = {}
_lock = threading.Lock()
WINDOW_S = 900


def throttled(key: str, limit: int = 5) -> bool:
    with _lock:
        now = time.time()
        _fails[key] = [t for t in _fails.get(key, []) if now - t < WINDOW_S]
        return len(_fails[key]) >= limit


def note_failure(key: str) -> None:
    with _lock:
        _fails.setdefault(key, []).append(time.time())


def clear_failures(key: str) -> None:
    with _lock:
        _fails.pop(key, None)


# ---------------------------------------------------------------- secrets at rest (Fernet)
@lru_cache(maxsize=1)
def _fernet() -> Fernet:
    raw = settings.secret_key
    if not raw:
        p = ROOT / "data" / "secret.key"
        p.parent.mkdir(parents=True, exist_ok=True)
        if not p.exists():
            p.write_text(secrets.token_urlsafe(48), encoding="utf-8")
        raw = p.read_text(encoding="utf-8").strip()
    key = base64.urlsafe_b64encode(hashlib.sha256(raw.encode()).digest())
    return Fernet(key)


def encrypt(plain: str) -> str:
    return _fernet().encrypt(plain.encode()).decode()


def decrypt(token: str | None) -> str:
    if not token:
        return ""
    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken:
        return ""
