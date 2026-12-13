"""People and their sign-in links: invitations, setting a password and resetting it.

NeoCortex's internal team and customer organizations use the same flow. Nobody types a password for someone else:
the person gets a one-time link by email and chooses their own.

  token      32 random bytes, single use, only its hash is stored. A new link replaces the older one.
  lifetime   7 days for an invitation, 1 hour for a password reset.
  link       the token is in the URL fragment, so it never reaches a server log or a Referer header.
  address    links are built from PUBLIC_BASE_URL (localhost in development), never from an unchecked Host header."""
from __future__ import annotations

import hashlib
import re
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, insert, update

from . import appdb, mailer, policy, security
from .config import settings

EMAIL_RE = re.compile(r'^[^@\s,;<>"]+@[^@\s,;<>"]+\.[^@\s,;<>"]+$')
TTL = {"invite": timedelta(days=7), "reset": timedelta(hours=1)}
INTERNAL_ROLE = "internal"
INVALID_LINK = "This link is invalid or has expired. Ask for a new one."
_LOCAL = re.compile(r"^https?://(localhost|127\.0\.0\.1|\[::1\])(:\d+)?/?$")


class AccountError(ValueError):
    """Message is safe to show to the person."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def base_url(request_base: str) -> str:
    base = settings.public_base_url
    if not base:
        if not _LOCAL.match(request_base or ""):
            raise AccountError("Set PUBLIC_BASE_URL to this app's https address before sending invitations.")
        base = request_base
    return base.rstrip("/")


def clean_email(email: str) -> str:
    email = (email or "").strip().lower()
    if len(email) > 255 or not EMAIL_RE.match(email):
        raise AccountError("Enter a valid email address.")
    return email


def clean_name(name: str) -> str:
    name = " ".join((name or "").split())
    if not 1 <= len(name) <= 120:
        raise AccountError("Enter a name of up to 120 characters.")
    return name


# ------------------------------------------------------------------ people
def create(email: str, name: str, *, org_id: str | None, role: str, password: str | None = None) -> dict:
    """A customer user (org_id and one of the roles) or a member of the internal team (no organization).
    Without a password the account waits as 'invited' until the person sets one from their email link."""
    email, name = clean_email(email), clean_name(name)
    staff = role == INTERNAL_ROLE
    if not staff and (role not in policy.ROLES or not org_id):
        raise AccountError("Unknown role.")
    if appdb.get_one(appdb.users, email=email):
        raise AccountError("That email already has a NeoCortex account.", 409)
    uid = appdb.new_id()
    with appdb.engine().begin() as c:
        c.execute(insert(appdb.users).values(
            id=uid, email=email, name=name, role=role, org_id=None if staff else org_id, is_staff=staff,
            password_hash=security.hash_password(password) if password else None,
            status="active" if password else "invited", policy_json="{}", identities_json="{}"))
    return appdb.get_one(appdb.users, id=uid)


def invite(email: str, name: str, *, org_id: str | None, role: str, request_base: str,
           invited_by: str) -> tuple[dict, dict]:
    """Create the account and email the person their set-password link."""
    base = base_url(request_base)                       # before creating, so a bad setup leaves no half-made account
    user = create(email, name, org_id=org_id, role=role)
    return user, send_link(user, base, invited_by=invited_by)


def public(u: dict) -> dict:
    meta = policy.ROLES.get(u["role"])
    return {"id": u["id"], "email": u["email"], "name": u["name"], "role": u["role"],
            "role_label": "NeoCortex team" if u.get("is_staff") else (meta or policy.ROLES["pm"])["label"],
            "status": u["status"],
            "last_login_at": u["last_login_at"].isoformat() if u.get("last_login_at") else None,
            "created_at": u["created_at"].isoformat() if u.get("created_at") else None}


def permissions(u: dict) -> set[str]:
    """Customer permissions. The internal team has none inside customer organizations."""
    if u.get("is_staff") or not u.get("org_id"):
        return set()
    return set(policy.ROLES.get(u["role"], policy.ROLES["pm"])["permissions"])


def _admins_left(org_id: str, excluding: str) -> int:
    return len([u for u in appdb.get_all(appdb.users, org_id=org_id)
                if u["role"] == "admin" and u["status"] == "active" and u["id"] != excluding])


def _staff_left(excluding: str) -> int:
    return len([u for u in appdb.get_all(appdb.users, is_staff=True) if u["status"] == "active" and u["id"] != excluding])


def member_changes(target: dict, *, actor_id: str, name: str | None = None, role: str | None = None,
                   status: str | None = None) -> tuple[dict, dict]:
    """The column values and the audit record for a change of name, role or status, with the lock-out guards."""
    vals: dict = {}
    changes: dict = {}
    uid, staff = target["id"], bool(target.get("is_staff"))
    last_admin = not staff and target["role"] == "admin" and target["status"] == "active" \
        and _admins_left(target["org_id"], uid) == 0
    if name is not None:
        vals["name"] = clean_name(name)
    if role is not None and role != target["role"]:
        if staff or role not in policy.ROLES:
            raise AccountError("Unknown role.")
        if last_admin:
            raise AccountError("There must be at least one active admin.")
        vals["role"] = role
        changes["role"] = [target["role"], role]
    if status is not None:
        if status not in ("active", "disabled"):
            raise AccountError("Status must be active or disabled.")
        if status == "disabled":
            if uid == actor_id or last_admin or (staff and target["status"] == "active" and _staff_left(uid) == 0):
                raise AccountError("You cannot disable yourself or the last admin.")
        elif not target["password_hash"]:
            status = "invited"                              # never set a password, so they still need a link
        if status != target["status"]:
            vals["status"] = status
            changes["status"] = [target["status"], status]
    return vals, changes


def apply(uid: str, vals: dict) -> dict:
    if vals:
        with appdb.engine().begin() as c:
            c.execute(update(appdb.users).where(appdb.users.c.id == uid).values(**vals))
    if "role" in vals or vals.get("status") == "disabled":
        security.end_all_sessions(uid)
    if vals.get("status") == "disabled":
        drop_tokens(uid)
    return appdb.get_one(appdb.users, id=uid)


# ------------------------------------------------------------------ one-time links
def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def drop_tokens(user_id: str) -> None:
    with appdb.engine().begin() as c:
        c.execute(delete(appdb.auth_tokens).where(appdb.auth_tokens.c.user_id == user_id))


def issue_token(user_id: str, purpose: str) -> str:
    token = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    drop_tokens(user_id)
    with appdb.engine().begin() as c:
        c.execute(delete(appdb.auth_tokens).where(appdb.auth_tokens.c.expires_at < now))
        c.execute(insert(appdb.auth_tokens).values(token_hash=_hash(token), user_id=user_id, purpose=purpose,
                                                   created_at=now, expires_at=now + TTL[purpose]))
    return token


def send_link(user: dict, base: str, *, invited_by: str | None = None) -> dict:
    """Email a set-password link. An invited person gets an invitation, anyone else a reset.
    Returns {delivery}. The link itself is returned only for an invitation that could not be emailed, so the
    person who invited them can pass it on. A reset link for an existing account is never handed to anyone."""
    if user["status"] == "disabled":
        raise AccountError("This account is disabled.")
    purpose = "invite" if user["status"] == "invited" else "reset"
    link = f"{base}/set-password#token={issue_token(user['id'], purpose)}"
    org = appdb.get_one(appdb.organizations, id=user["org_id"]) if user.get("org_id") else None
    where = f"the {org['name']} workspace in NeoCortex" if org else "the NeoCortex internal team"
    if purpose == "invite":
        subject = "You are invited to NeoCortex"
        body = (f"Hello {user['name']},\n\n{invited_by or 'An admin'} invited you to {where}.\n\n"
                f"Set your password to get started:\n{link}\n\n"
                "The link works once and expires in 7 days. If you did not expect this, you can ignore it.")
    else:
        subject = "Set your NeoCortex password"
        body = (f"Hello {user['name']},\n\nUse this link to set a new password for your NeoCortex account:\n{link}\n\n"
                "The link works once and expires in 1 hour. If you did not ask for it, ignore this message. "
                "Your password has not changed.")
    delivery = mailer.send(user["email"], subject, body)
    out = {"delivery": delivery}
    if purpose == "invite" and delivery != "sent":
        out["link"] = link
    return out


def lookup(token: str) -> tuple[dict, str] | None:
    row = appdb.get_one(appdb.auth_tokens, token_hash=_hash(token or ""))
    if not row:
        return None
    expires = row["expires_at"] if row["expires_at"].tzinfo else row["expires_at"].replace(tzinfo=timezone.utc)
    if expires < datetime.now(timezone.utc):
        return None
    user = appdb.get_one(appdb.users, id=row["user_id"])
    if not user or user["status"] == "disabled":
        return None
    return user, row["purpose"]


def set_password(token: str, password: str) -> dict:
    if (problem := security.password_problem(password)):
        raise AccountError(problem)                          # checked first, so a weak password keeps the link alive
    found = lookup(token)
    if not found:
        raise AccountError(INVALID_LINK)
    user = found[0]
    with appdb.engine().begin() as c:
        used = c.execute(delete(appdb.auth_tokens).where(appdb.auth_tokens.c.token_hash == _hash(token))).rowcount
        if not used:                                         # someone used it a moment ago
            raise AccountError(INVALID_LINK)
        c.execute(update(appdb.users).where(appdb.users.c.id == user["id"]).values(
            password_hash=security.hash_password(password), status="active"))
    drop_tokens(user["id"])
    security.end_all_sessions(user["id"])
    security.clear_failures(f"e:{user['email']}")
    return appdb.get_one(appdb.users, id=user["id"])
