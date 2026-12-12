"""OAuth 2.0 for connectors: authorization code with PKCE, client credentials, refresh and revoke.

What keeps this safe:
  state      random, single use, ten minutes, tied to the admin and the browser session that started it.
  PKCE       S256 on every authorization code flow, so a leaked code is useless on its own.
  hosts      every URL is built by the connector from validated settings. Redirects are never followed and
             no URL taken from a vendor response is ever called.
  tokens     encrypted at rest, never returned by the API, never logged or traced.
  binding    a token is tied to the endpoint, client and scope it was issued for. Changing any of those
             (another subdomain, account or role) makes the old token unusable and removes it.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
import secrets
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlencode

import httpx
from sqlalchemy import delete, insert, select, update

from . import appdb, security
from .base_errors import ConnectorError
from .config import settings

log = logging.getLogger("neocortex.oauth")

CALLBACK_PATH = "/oauth/callback"
PENDING_MINUTES = 10
EXPIRY_MARGIN_S = 60
_CODE_RE = re.compile(r"^[a-z][a-z0-9_]{1,59}$")
_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


class OAuthError(ConnectorError):
    """A short message that is safe to show to an admin. `code` is the vendor's OAuth error code."""

    def __init__(self, message: str, code: str = "failed"):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class OAuthSpec:
    grant: str                          # "authorization_code" or "client_credentials"
    token_url: str
    authorize_url: str = ""
    registration_url: str = ""          # RFC 7591. Used when no client id is configured.
    revoke_url: str = ""
    revoke_style: str = ""              # "rfc7009" (POST the token) or "bearer_delete" (DELETE with the token)
    scope: str = ""
    client_auth: str = "post"           # "basic" or "post". A public client sends no secret either way.
    resource: str = ""                  # RFC 8707, names the MCP server the token is for


def http() -> httpx.Client:
    """One place builds every outbound client, so tests can swap the network for a fake vendor."""
    return httpx.Client(timeout=httpx.Timeout(30.0, connect=8.0), follow_redirects=False,
                        headers={"User-Agent": "NeoCortex/1.0"})


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(d: datetime | None) -> datetime | None:
    return d.replace(tzinfo=timezone.utc) if d and not d.tzinfo else d


def _lock(cid: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(cid, threading.Lock())


def _sha(*parts: str) -> str:
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def binding(spec: OAuthSpec, client_id: str) -> str:
    return _sha(spec.grant, spec.token_url, spec.authorize_url, client_id, spec.scope, spec.resource)


def redirect_uri(request_base: str = "") -> str:
    """The callback the vendor sends the browser back to. It must match what is registered with the vendor."""
    base = settings.public_base_url
    if not base:
        m = re.match(r"^https?://(localhost|127\.0\.0\.1|\[::1\])(:\d+)?/?$", request_base or "")
        if not m:
            raise OAuthError("Set PUBLIC_BASE_URL to this app's https address before connecting a source.")
        base = request_base
    return base.rstrip("/") + CALLBACK_PATH


# ---------------------------------------------------------------- client identity
def _client_row(cid: str) -> dict | None:
    return appdb.get_one(appdb.oauth_clients, connector_id=cid)


def client_of(conn, spec: OAuthSpec) -> tuple[str, str]:
    """(client_id, client_secret): what the admin entered, else what was registered with the vendor."""
    cid = str(conn.config.get("client_id") or "").strip()
    if cid:
        return cid, conn.secrets.get("client_secret", "")
    row = _client_row(conn.rec["id"])
    if row and spec.registration_url:
        data = json.loads(security.decrypt(row["data_enc"]) or "{}")
        if data.get("registration_url") == spec.registration_url:
            return data.get("client_id", ""), data.get("client_secret", "")
    return "", ""


def _register(conn, spec: OAuthSpec, uri: str) -> tuple[str, str]:
    """Dynamic client registration, for vendors whose MCP server hands out client ids on request."""
    row = _client_row(conn.rec["id"])
    if row:
        data = json.loads(security.decrypt(row["data_enc"]) or "{}")
        if data.get("registration_url") == spec.registration_url and data.get("redirect_uri") == uri:
            return data["client_id"], data.get("client_secret", "")
    body = {"client_name": "NeoCortex", "redirect_uris": [uri], "response_types": ["code"],
            "grant_types": ["authorization_code", "refresh_token"], "token_endpoint_auth_method": "none"}
    if spec.scope:
        body["scope"] = spec.scope
    try:
        with http() as c:
            r = c.post(spec.registration_url, json=body, headers={"Accept": "application/json"})
        data = r.json() if r.status_code in (200, 201) else {}
    except (httpx.HTTPError, ValueError) as e:
        raise OAuthError("Could not register NeoCortex with the vendor. Try again.") from e
    if not data.get("client_id"):
        raise OAuthError(f"The vendor refused to register NeoCortex (HTTP {r.status_code}).", "registration_failed")
    store = {"client_id": data["client_id"], "client_secret": data.get("client_secret", ""),
             "registration_url": spec.registration_url, "redirect_uri": uri}
    with appdb.engine().begin() as c:
        c.execute(delete(appdb.oauth_clients).where(appdb.oauth_clients.c.connector_id == conn.rec["id"]))
        c.execute(insert(appdb.oauth_clients).values(connector_id=conn.rec["id"],
                                                     data_enc=security.encrypt(json.dumps(store))))
    return store["client_id"], store["client_secret"]


# ---------------------------------------------------------------- token endpoint
def _error_code(r: httpx.Response) -> str:
    """Only the short OAuth error code is kept. Vendor descriptions can echo back what we sent."""
    try:
        code = str(r.json().get("error", ""))
    except (ValueError, AttributeError):
        code = ""
    return code if _CODE_RE.match(code) else f"http_{r.status_code}"


def _token_request(spec: OAuthSpec, client_id: str, client_secret: str, form: dict) -> dict:
    headers = {"Accept": "application/json"}
    body = dict(form)
    if spec.client_auth == "basic" and client_secret:
        pair = f"{quote(client_id, safe='')}:{quote(client_secret, safe='')}"
        headers["Authorization"] = "Basic " + base64.b64encode(pair.encode()).decode()
    else:
        body["client_id"] = client_id
        if client_secret:
            body["client_secret"] = client_secret
    try:
        with http() as c:
            r = c.post(spec.token_url, data=body, headers=headers)
    except httpx.HTTPError as e:
        raise OAuthError("Could not reach the vendor's sign-in service.", "unreachable") from e
    if r.status_code not in (200, 201):
        code = _error_code(r)
        raise OAuthError(f"The vendor refused the token request ({code}).", code)
    try:
        data = r.json()
        if not data.get("access_token"):
            raise ValueError
    except (ValueError, AttributeError) as e:
        raise OAuthError("The vendor's reply had no access token.", "no_token") from e
    return data


def _expires(data: dict) -> datetime | None:
    try:
        secs = int(data.get("expires_in") or 0)
    except (TypeError, ValueError):
        return None
    return _now() + timedelta(seconds=secs) if secs > 0 else None


def _save(cid: str, bound: str, data: dict, user_email: str | None, keep: dict | None = None) -> None:
    tokens = {"access_token": data["access_token"],
              "refresh_token": data.get("refresh_token") or (keep or {}).get("refresh_token", "")}
    vals = {"data_enc": security.encrypt(json.dumps(tokens)), "binding": bound, "expires_at": _expires(data),
            "needs_reconnect": False}
    t = appdb.oauth_tokens
    with appdb.engine().begin() as c:
        if keep is not None:
            c.execute(update(t).where(t.c.connector_id == cid).values(**vals))
            return
        c.execute(delete(t).where(t.c.connector_id == cid))
        c.execute(insert(t).values(connector_id=cid, connected_by=user_email, connected_at=_now(), **vals))


def _row(cid: str) -> dict | None:
    return appdb.get_one(appdb.oauth_tokens, connector_id=cid)


# ---------------------------------------------------------------- authorization code flow
def start(conn, user: dict, session_token: str, uri: str) -> str:
    """Returns the vendor URL the admin's browser should open."""
    spec = conn.oauth_spec()
    if spec.grant != "authorization_code":
        raise OAuthError("This source has no sign-in page. Use Connect.")
    client_id, secret = client_of(conn, spec) if str(conn.config.get("client_id") or "").strip() else ("", "")
    if not client_id:
        if not spec.registration_url:
            raise OAuthError("Enter the OAuth client ID and secret, then save.")
        client_id, secret = _register(conn, spec, uri)
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    p = appdb.oauth_pending
    with appdb.engine().begin() as c:
        c.execute(delete(p).where(p.c.expires_at < _now()))
        c.execute(delete(p).where((p.c.connector_id == conn.rec["id"]) & (p.c.user_id == user["id"])))
        c.execute(insert(p).values(
            state_hash=_sha(state), connector_id=conn.rec["id"], user_id=user["id"],
            session_hash=_sha(session_token or ""), expires_at=_now() + timedelta(minutes=PENDING_MINUTES),
            data_enc=security.encrypt(json.dumps({"verifier": verifier, "redirect_uri": uri,
                                                  "binding": binding(spec, client_id)}))))
    params = {"response_type": "code", "client_id": client_id, "redirect_uri": uri, "state": state,
              "code_challenge": challenge, "code_challenge_method": "S256"}
    if spec.scope:
        params["scope"] = spec.scope
    if spec.resource:
        params["resource"] = spec.resource
    return spec.authorize_url + "?" + urlencode(params)


def take_pending(state: str, user: dict, session_token: str) -> dict:
    """Use up a state value. It is deleted before anything else, so it can never be replayed."""
    p = appdb.oauth_pending
    key = _sha(state or "")
    with appdb.engine().begin() as c:
        row = c.execute(select(p).where(p.c.state_hash == key)).first()
        if row:
            c.execute(delete(p).where(p.c.state_hash == key))
    if not row or _aware(row.expires_at) < _now():
        raise OAuthError("This sign-in link has expired. Start again from Connect.", "expired")
    if row.user_id != user["id"] or row.session_hash != _sha(session_token or ""):
        raise OAuthError("This sign-in was started by another session. Start again from Connect.", "wrong_session")
    return {"connector_id": row.connector_id, **json.loads(security.decrypt(row.data_enc) or "{}")}


def finish(conn, pending: dict, code: str, user: dict) -> None:
    """Exchange the code for tokens and store them."""
    spec = conn.oauth_spec()
    client_id, secret = client_of(conn, spec)
    if binding(spec, client_id) != pending.get("binding"):
        raise OAuthError("The connection settings changed during sign-in. Start again.", "changed")
    form = {"grant_type": "authorization_code", "code": code, "redirect_uri": pending["redirect_uri"],
            "code_verifier": pending["verifier"]}
    if spec.resource:
        form["resource"] = spec.resource
    with _lock(conn.rec["id"]):
        _save(conn.rec["id"], pending["binding"], _token_request(spec, client_id, secret, form), user.get("email"))


# ---------------------------------------------------------------- using tokens
def _client_credentials(conn, spec: OAuthSpec, user_email: str | None, keep: dict | None) -> str:
    client_id, secret = client_of(conn, spec)
    if not client_id or not secret:
        raise OAuthError("Enter the client ID and secret, then save.")
    form = {"grant_type": "client_credentials"}
    if spec.scope:
        form["scope"] = spec.scope
    data = _token_request(spec, client_id, secret, form)
    _save(conn.rec["id"], binding(spec, client_id), data, user_email, keep=keep)
    return data["access_token"]


def connect_client(conn, user: dict) -> None:
    """Client credentials: no browser step. Fetch a token now so bad credentials show at once."""
    spec = conn.oauth_spec()
    if spec.grant != "client_credentials":
        raise OAuthError("This source signs in through the vendor's page.")
    with _lock(conn.rec["id"]):
        _client_credentials(conn, spec, user.get("email"), keep=None)


def access_token(conn, force: bool = False) -> str:
    """A token that is good right now, refreshing when needed. One refresh at a time per connector,
    because some vendors cancel the old refresh token the moment they issue a new one."""
    cid = conn.rec["id"]
    spec = conn.oauth_spec()
    with _lock(cid):
        row = _row(cid)
        client_id, secret = client_of(conn, spec)
        if not row or row["binding"] != binding(spec, client_id):
            raise OAuthError("Not connected. Open the connector and choose Connect.", "not_connected")
        tokens = json.loads(security.decrypt(row["data_enc"]) or "{}")
        exp = _aware(row["expires_at"])
        fresh = not exp or exp - timedelta(seconds=EXPIRY_MARGIN_S) > _now()
        if fresh and not force and not row["needs_reconnect"] and tokens.get("access_token"):
            return tokens["access_token"]
        if spec.grant == "client_credentials":
            return _client_credentials(conn, spec, row["connected_by"], keep=tokens)
        if row["needs_reconnect"] or not tokens.get("refresh_token"):
            _mark_reconnect(cid)
            raise OAuthError("The sign-in has expired. Open the connector and reconnect.", "reconnect")
        form = {"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"]}
        if spec.resource:
            form["resource"] = spec.resource
        try:
            data = _token_request(spec, client_id, secret, form)
        except OAuthError as e:
            if e.code in ("invalid_grant", "invalid_client", "unauthorized_client"):
                _mark_reconnect(cid)
                raise OAuthError("The vendor no longer accepts this sign-in. Reconnect.", "reconnect") from e
            raise
        _save(cid, row["binding"], data, row["connected_by"], keep=tokens)
        return data["access_token"]


def _mark_reconnect(cid: str) -> None:
    with appdb.engine().begin() as c:
        c.execute(update(appdb.oauth_tokens).where(appdb.oauth_tokens.c.connector_id == cid).values(needs_reconnect=True))


def status(conn) -> dict:
    """For the admin screen. No token material."""
    out = {"connected": False, "needs_reconnect": False, "connected_by": None, "connected_at": None,
           "expires_at": None}
    row = _row(conn.rec["id"])
    if not row:
        return out
    try:
        spec = conn.oauth_spec()
    except ConnectorError:
        return out
    if row["binding"] != binding(spec, client_of(conn, spec)[0]):
        return out
    return {"connected": not row["needs_reconnect"], "needs_reconnect": bool(row["needs_reconnect"]),
            "connected_by": row["connected_by"],
            "connected_at": _aware(row["connected_at"]).isoformat() if row["connected_at"] else None,
            "expires_at": _aware(row["expires_at"]).isoformat() if row["expires_at"] else None}


# ---------------------------------------------------------------- ending a connection
def disconnect(conn) -> str:
    """Revoke at the vendor where it allows that, then delete our copy. Returns a sentence for the admin."""
    cid = conn.rec["id"]
    row = _row(cid)
    revoked = False
    if row:
        try:
            spec = conn.oauth_spec()
            client_id, secret = client_of(conn, spec)
            tokens = json.loads(security.decrypt(row["data_enc"]) or "{}")
            if spec.revoke_url and row["binding"] == binding(spec, client_id):
                with http() as c:
                    if spec.revoke_style == "bearer_delete":
                        r = c.delete(spec.revoke_url, headers={"Authorization": f"Bearer {tokens['access_token']}"})
                    else:
                        form = {"token": tokens.get("refresh_token") or tokens["access_token"], "client_id": client_id}
                        if secret:
                            form["client_secret"] = secret
                        r = c.post(spec.revoke_url, data=form)
                revoked = r.status_code in (200, 204)
        except (ConnectorError, httpx.HTTPError, KeyError):
            log.info("Could not revoke the token for connector %s", cid)
    forget(cid, keep_client=True)
    return ("Disconnected and revoked at the vendor." if revoked else
            "Disconnected. NeoCortex deleted its tokens. Also remove the app's access in the vendor's settings.")


def forget(cid: str, keep_client: bool = False) -> None:
    with appdb.engine().begin() as c:
        c.execute(delete(appdb.oauth_tokens).where(appdb.oauth_tokens.c.connector_id == cid))
        c.execute(delete(appdb.oauth_pending).where(appdb.oauth_pending.c.connector_id == cid))
        if not keep_client:
            c.execute(delete(appdb.oauth_clients).where(appdb.oauth_clients.c.connector_id == cid))


def forget_if_stale(conn) -> bool:
    """After an edit: drop tokens that no longer match the settings they were issued for."""
    row = _row(conn.rec["id"])
    if not row:
        return False
    try:
        spec = conn.oauth_spec()
        if row["binding"] == binding(spec, client_of(conn, spec)[0]):
            return False
    except ConnectorError:
        pass
    forget(conn.rec["id"], keep_client=True)
    return True


class HideCallbackQuery(logging.Filter):
    """Keeps the one-time code and state out of the server's access log."""

    def filter(self, record: logging.LogRecord) -> bool:
        a = record.args
        if isinstance(a, tuple) and len(a) >= 3 and str(a[2]).startswith(CALLBACK_PATH):
            record.args = (*a[:2], CALLBACK_PATH, *a[3:])
        return True
