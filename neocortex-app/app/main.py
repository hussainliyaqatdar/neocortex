"""NeoCortex app: FastAPI serving the API and the static UI."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

from fastapi import Depends, FastAPI, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import update

from . import (accounts, appdb, audit, connectors, db, documents, drafting, exports, fake_llm, granola, intake, internal,
               knowledge, mailer, metricsql, oauth, ontology, orgs, policy, security, starters, tenancy, tracing)
from .config import settings
from .pipeline import STOPPED, execute_run
from .redact import redactor
from .runs import cost_usd, store

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("neocortex")
logging.getLogger("uvicorn.access").addFilter(oauth.HideCallbackQuery())   # never log the one-time OAuth code
STATIC = Path(__file__).resolve().parent / "static"
COOKIE = "nc_session"

def warehouse_list() -> list[dict]:
    """The warehouses a person can pick on the Analysis page, the one agents use by default first, each with starter questions."""
    live = settings.llm_mode == "live"
    out = []
    for rec in connectors.list_all():
        cls = connectors.REGISTRY.get(rec["kind"])
        if not cls or cls.category != "sql" or not rec["enabled"]:
            continue
        ok, why = connectors.usable(rec)
        tables = len(connectors.exposure_of(rec))
        problem = f"Not available: {why}." if not ok else "No tables are in scope yet. An admin can choose them under Connections." if not tables else ""
        out.append({"id": rec["id"], "name": rec["name"], "label": cls.label, "primary": connectors.is_primary(rec),
                    "ready": not problem, "problem": problem, "tables": tables,
                    "suggestions": starters.for_warehouse(rec, live) if not problem else []})
    out.sort(key=lambda w: (not w["primary"], not w["ready"]))
    return out


def starters_for_default() -> list[dict]:
    first = next((w for w in warehouse_list() if w["ready"]), None)
    return first["suggestions"] if first else []


_tasks: set[asyncio.Task] = set()
_run_tasks: dict[str, asyncio.Task] = {}      # run id -> the task running it, so a person can stop it


# ------------------------------------------------------------------ startup

def _bootstrap_users(org_id: str) -> None:
    def add(email: str, name: str, role: str, password: str | None, **note) -> dict | None:
        try:
            u = accounts.create(email, name, org_id=org_id, role=role, password=password)
        except accounts.AccountError as e:
            log.warning("Could not create %s: %s", email, e)
            return None
        audit.record("user.bootstrap", actor_type="system", resource=u["email"], decision="allow", role=role,
                     org_id=u["org_id"], **note)
        return u

    if settings.admin_email and settings.admin_password and not appdb.get_one(appdb.users, email=settings.admin_email):
        add(settings.admin_email, "Admin", "admin", settings.admin_password)
    if settings.demo_users:
        pw = settings.demo_password
        if not pw:
            pw = "Demo-" + secrets.token_urlsafe(9)
            log.warning("DEMO_USERS is on and DEMO_PASSWORD is not set. Generated demo password: %s", pw)
        demo = [("alex@demo.neocortex", "Alex (admin)", "admin", {}),
                ("maya@demo.neocortex", "Maya (PM)", "pm", {}),
                ("sam@demo.neocortex", "Sam (limited PM)", "pm",
                 {"sources": {"calls": False}})]
        for email, name, role, pol in demo:
            if not appdb.get_one(appdb.users, email=email):
                u = add(email, name, role, pw, demo=True)
                if u and pol:
                    accounts.apply(u["id"], {"policy_json": json.dumps(pol)})
    # The first member of NeoCortex's own team. Never created on the open sign-in screen, and never a demo account.
    email = settings.internal_admin_email
    if email:
        existing = appdb.get_one(appdb.users, email=email)
        if not existing:
            add(email, "NeoCortex engineering", accounts.INTERNAL_ROLE, settings.internal_admin_password or None)
        elif not existing["is_staff"]:
            log.warning("INTERNAL_ADMIN_EMAIL belongs to a customer account. Use a different email for the internal team.")


@asynccontextmanager
async def lifespan(app: FastAPI):
    info = await asyncio.to_thread(db.ensure_seeded)
    log.info("Demo data: %s", info)
    await asyncio.to_thread(appdb.init)
    default_org = await asyncio.to_thread(orgs.ensure_default, "NovaCart" if settings.demo_users else "My organization")
    await asyncio.to_thread(orgs.add_demo_data, default_org)
    await asyncio.to_thread(orgs.replace_old_demo_warehouses)
    await asyncio.to_thread(_bootstrap_users, default_org)
    n = await asyncio.to_thread(store.load)
    log.info("Loaded %d saved runs", n)

    def names() -> set[str]:
        from sqlalchemy import text
        with db.write_engine().connect() as c:
            return {r[0] for r in c.execute(text("SELECT name FROM customers"))}

    redactor.set_known_names((await asyncio.to_thread(names)) | granola.known_names_from_fixture())
    tracing.setup()
    log.info("LLM mode: %s | Langfuse: %s | App DB: %s | Data DB: %s", settings.llm_mode, tracing.enabled(),
             "postgres" if settings.app_database_url.startswith("postgresql") else "sqlite", settings.data_dialect)
    yield
    tracing.shutdown()


app = FastAPI(title="NeoCortex", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(fake_llm.router)
app.include_router(internal.router)


# ------------------------------------------------------------------ auth middleware

PUBLIC_API = {"/api/health", "/api/auth/status", "/api/auth/login", "/api/auth/setup", "/api/auth/forgot",
              "/api/auth/link", "/api/auth/set-password"}
ANY_ACCOUNT_API = {"/api/config", "/api/auth/logout"}       # signed in, with or without an organization


@app.middleware("http")
async def guard(request: Request, call_next):
    path = request.url.path
    if path.startswith("/fake-llm"):
        if (request.client.host if request.client else "") not in ("127.0.0.1", "::1"):
            return JSONResponse({"detail": "Not found"}, status_code=404)
        return await call_next(request)
    request.state.user = None
    org_id = None
    if path.startswith("/api/"):
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            origin = request.headers.get("origin")
            if request.headers.get("x-nc-csrf") != "1" or (origin and urlparse(origin).netloc != request.headers.get("host")):
                return JSONResponse({"detail": "Blocked: cross-site request"}, status_code=403)
        if path not in PUBLIC_API:
            user = await asyncio.to_thread(security.user_for_token, request.cookies.get(COOKIE))
            if not user:
                return JSONResponse({"detail": "Sign in required"}, status_code=401)
            request.state.user = user
            org_id = user["org_id"]
            if path.startswith("/api/internal/"):
                if not user["is_staff"]:             # the panel does not exist for anyone else
                    return JSONResponse({"detail": "Not found"}, status_code=404)
            elif not org_id and path not in ANY_ACCOUNT_API:
                return JSONResponse({"detail": "This account belongs to no organization."}, status_code=403)
    with tenancy.use(org_id):
        resp = await call_next(request)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Cache-Control"] = "no-store" if path.startswith("/api/") else "no-cache"
    return resp


def me(request: Request) -> dict:
    return request.state.user


def need(permission: str):
    def dep(request: Request) -> dict:
        u = request.state.user
        if permission not in accounts.permissions(u):
            audit.record("access.denied", user=u, resource=request.url.path, decision="deny", permission=permission)
            raise HTTPException(403, "You do not have permission to do that.")
        return u
    return dep


def public_user(u: dict) -> dict:
    org = orgs.get(u.get("org_id"))
    return {**accounts.public(u), "permissions": sorted(accounts.permissions(u)), "internal": bool(u.get("is_staff")),
            "org": org["name"] if org else None}


def _aerr(e: accounts.AccountError) -> HTTPException:
    return HTTPException(e.status, str(e))


# ------------------------------------------------------------------ auth endpoints

class Login(BaseModel):
    email: str
    password: str


class Setup(BaseModel):
    email: str
    name: str = Field(min_length=1, max_length=120)
    password: str


def _start_session(resp: Response, user: dict) -> None:
    token = security.create_session(user["id"])
    resp.set_cookie(COOKIE, token, httponly=True, samesite="lax", secure=settings.cookie_secure,
                    max_age=settings.session_ttl_h * 3600, path="/")
    with appdb.engine().begin() as c:
        from datetime import datetime, timezone
        c.execute(update(appdb.users).where(appdb.users.c.id == user["id"]).values(last_login_at=datetime.now(timezone.utc)))


@app.get("/api/auth/status")
async def auth_status(request: Request):
    user = await asyncio.to_thread(security.user_for_token, request.cookies.get(COOKIE))
    n = len(await asyncio.to_thread(appdb.get_all, appdb.users))
    out = {"setup_needed": n == 0, "user": public_user(user) if user else None}
    if settings.demo_users and not user:
        # Emails only, never the password. Only present when DEMO_USERS is on (local demos).
        out["demo_accounts"] = [{"email": "alex@demo.neocortex", "label": "Alex, admin"},
                                {"email": "maya@demo.neocortex", "label": "Maya, PM"},
                                {"email": "sam@demo.neocortex", "label": "Sam, limited PM"}]
    return out


@app.post("/api/auth/setup")
async def auth_setup(body: Setup, response: Response):
    """Create the first admin of the default organization. Only works while there are no users at all."""
    if await asyncio.to_thread(appdb.get_all, appdb.users):
        raise HTTPException(403, "Setup is already done.")
    if (p := security.password_problem(body.password)):
        raise HTTPException(400, p)
    try:
        user = await asyncio.to_thread(accounts.create, body.email, body.name, org_id=orgs.default_id(), role="admin",
                                       password=body.password)
    except accounts.AccountError as e:
        raise _aerr(e) from e
    await asyncio.to_thread(_start_session, response, user)
    audit.record("auth.setup", user=user, resource=user["email"], decision="allow", role="admin")
    return {"user": public_user(user)}


@app.post("/api/auth/login")
async def auth_login(body: Login, request: Request, response: Response):
    email = body.email.strip().lower()
    ip = request.client.host if request.client else "?"
    keys = [f"e:{email}", f"i:{ip}"]
    if security.throttled(keys[0], 5) or security.throttled(keys[1], 30):
        audit.record("auth.login_blocked", resource=email, decision="deny", actor_type="system", ip=ip)
        raise HTTPException(429, "Too many failed attempts. Try again in 15 minutes.")
    user = await asyncio.to_thread(appdb.get_one, appdb.users, email=email)
    ok = bool(user) and user["status"] == "active" and await asyncio.to_thread(
        security.verify_password, body.password, user["password_hash"])
    if not ok:
        for k in keys:
            security.note_failure(k)
        audit.record("auth.login_failed", resource=email, decision="deny", actor_type="system", ip=ip,
                     org_id=user["org_id"] if user else None)
        await asyncio.sleep(0.4)
        raise HTTPException(401, "Wrong email or password.")
    for k in keys:
        security.clear_failures(k)
    await asyncio.to_thread(_start_session, response, user)
    audit.record("auth.login", user=user, resource=email, decision="allow", ip=ip)
    return {"user": public_user(user)}


@app.post("/api/auth/logout")
async def auth_logout(request: Request, response: Response):
    token = request.cookies.get(COOKIE)
    user = await asyncio.to_thread(security.user_for_token, token)
    await asyncio.to_thread(security.end_session, token)
    response.delete_cookie(COOKIE, path="/")
    if user:
        audit.record("auth.logout", user=user, resource=user["email"], decision="allow")
    return {"ok": True}


# ------------------------------------------------------------------ set and forgot password

class Forgot(BaseModel):
    email: str


class LinkToken(BaseModel):
    token: str


class NewPassword(BaseModel):
    token: str
    password: str


SENT = "If that email has a NeoCortex account, a link to set the password is on its way."
NO_MAIL = "Password email is not set up on this server. Ask your admin."


def _throttle(key: str, limit: int) -> None:
    if security.throttled(key, limit):
        raise HTTPException(429, "Too many requests. Try again in 15 minutes.")
    security.note_failure(key)


def _send_reset(email: str, base: str, ip: str) -> None:
    user = appdb.get_one(appdb.users, email=email)
    if not user or user["status"] == "disabled":
        return
    out = accounts.send_link(user, base)                  # any link it returns is dropped: the requester is anonymous
    audit.record("auth.password_link", actor_type="system", resource=email, decision="info", org_id=user["org_id"],
                 delivery=out["delivery"], ip=ip)


@app.post("/api/auth/forgot")
async def auth_forgot(body: Forgot, request: Request):
    """The answer is the same whether or not the account exists, and the email is sent after it."""
    email = body.email.strip().lower()
    if not accounts.EMAIL_RE.match(email):
        raise HTTPException(400, "Enter a valid email address.")
    ip = request.client.host if request.client else "?"
    _throttle(f"fi:{ip}", 20)
    how = mailer.mode()
    if how == "off":
        return {"ok": False, "message": NO_MAIL}
    try:
        base = accounts.base_url(str(request.base_url))
    except accounts.AccountError as e:
        log.error("Cannot build password links: %s", e)
        return {"ok": False, "message": NO_MAIL}
    if not security.throttled(f"fe:{email}", 3):
        security.note_failure(f"fe:{email}")
        task = asyncio.create_task(asyncio.to_thread(_send_reset, email, base, ip))
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)
    return {"ok": True, "message": SENT, "outbox": how == "outbox"}


@app.post("/api/auth/link")
async def auth_link(body: LinkToken, request: Request):
    """What a set-password link is for, so the page can show whose password is being set."""
    _throttle(f"li:{request.client.host if request.client else '?'}", 60)
    found = await asyncio.to_thread(accounts.lookup, body.token)
    if not found:
        raise HTTPException(400, accounts.INVALID_LINK)
    user, purpose = found
    return {"email": user["email"], "name": user["name"], "purpose": purpose}


@app.post("/api/auth/set-password")
async def auth_set_password(body: NewPassword, request: Request):
    ip = request.client.host if request.client else "?"
    _throttle(f"li:{ip}", 60)
    try:
        user = await asyncio.to_thread(accounts.set_password, body.token, body.password)
    except accounts.AccountError as e:
        raise _aerr(e) from e
    audit.record("auth.password_set", user=user, resource=user["email"], decision="allow", ip=ip)
    return {"email": user["email"]}


# HEAD too: an uptime pinger can then ask without a body, so its reply size limit is never reached.
@app.api_route("/api/health", methods=["GET", "HEAD"])
async def health():
    return {"ok": True}


# ------------------------------------------------------------------ config, me, runs

@app.get("/api/config")
async def config(user: dict = Depends(me)):
    return {
        # which model answers is not for customers: only NeoCortex's own team sees its name
        "llm_mode": settings.llm_mode, "model": (settings.llm_model if settings.llm_mode == "live" else "Scripted demo model") if user.get("is_staff") else "",
        "suggestions": await asyncio.to_thread(starters_for_default), "runs_today": store.runs_today(), "max_runs_per_day": settings.max_runs_per_day,
        "cloud_mode": settings.llm_mode == "live", "user": public_user(user),
    }


@app.get("/api/me")
async def whoami(user: dict = Depends(me)):
    ep = await asyncio.to_thread(policy.effective, user)
    return {"user": public_user(user), "actions": ep.actions, "notes": ep.notes,
            "sources": {"warehouse": ep.sql_allowed, "calls": ep.calls_allowed,
                        "tickets": (ep.sql_allowed and "support_tickets" in ep.tables) or "support" in ep.app_sources,
                        "clickstream": "clickstream" in ep.app_sources, "recordings": "recordings" in ep.app_sources}}


class NewRun(BaseModel):
    hypothesis: str
    warehouse_id: str | None = None      # which connected warehouse to analyse. Empty means the one agents use by default.


@app.get("/api/warehouses")
async def warehouses(user: dict = Depends(me)):
    """What the Analysis page offers in its warehouse picker."""
    items = await asyncio.to_thread(warehouse_list)
    return {"warehouses": items, "default": next((w["id"] for w in items if w["ready"]), None)}


def _can_see(user: dict, run) -> bool:
    return run.org_id == user["org_id"] and (run.user_id == user["id"] or user["role"] in ("admin", "reviewer"))


def _public(run, after=0):
    d = run.to_dict(include_events=False)
    d["events"] = [{k: v for k, v in e.items() if k != "model"} for e in run.events[after:]]     # the model's name stays internal
    d["event_count"] = len(run.events)
    if run.status in ("queued", "running"):
        d["queries"], d["report"] = {}, None
    for k in ("trace_url", "prompt_versions", "share_content", "synthetic", "model"):    # internal panel only
        d.pop(k, None)
    d["cost_usd_est"] = cost_usd(run)
    return d


@app.post("/api/runs")
async def create_run(body: NewRun, user: dict = Depends(need("run_analysis"))):
    h = body.hypothesis.strip()
    if not 10 <= len(h) <= 1000:
        raise HTTPException(400, "Write a hypothesis between 10 and 1,000 characters.")
    wid = (body.warehouse_id or "").strip() or None
    if wid:
        wrec = await asyncio.to_thread(connectors.get, wid)
        wcls = connectors.REGISTRY.get(wrec["kind"]) if wrec else None
        if not wrec or not wcls or wcls.category != "sql" or not wrec["enabled"]:
            raise HTTPException(400, "Choose one of the warehouses that are connected.")
    ep = await asyncio.to_thread(policy.effective, user, wid)
    if wid and not ep.sql_allowed:
        raise HTTPException(400, "You cannot query that warehouse right now. " + (ep.notes[0] if ep.notes else "Pick another one."))
    if not ep.actions.get("run"):
        audit.record("run.start", user=user, resource="", decision="deny", reason="run action revoked for this user")
        raise HTTPException(403, "Running analyses is switched off for your account.")
    if settings.llm_mode == "live" and settings.max_runs_per_day > 0 and store.runs_today() >= settings.max_runs_per_day:
        raise HTTPException(429, f"Daily limit of {settings.max_runs_per_day} live runs reached. Try again tomorrow.")
    # input guardrail: nothing is queried and no run is created unless this reads as a product hypothesis
    used = [connectors.get(cid) for cid in (ep.sql_connector_id, ep.calls_connector_id, *ep.app_sources.values()) if cid]
    verdict = await intake.check(h, user["id"], share_content=all(connectors.cloud_ok(r) for r in used))
    if not verdict.accepted:
        audit.record("input.rejected", user=user, resource="", decision="deny", question=redactor.text(h),
                     category=verdict.category, method=verdict.method)
        raise HTTPException(422, {"code": "not_hypothesis", "message": "This is not a question the data can answer or a hypothesis to test.",
                                  "reason": verdict.reason, "suggestion": verdict.suggestion, "category": verdict.category})
    run = store.create(h, ep.key, user["id"], user["org_id"])
    if ep.sql_connector_id:
        run.warehouse_id = ep.sql_connector_id
        run.warehouse_name = (connectors.get(ep.sql_connector_id) or {}).get("name", "")
    run.llm_mode = settings.llm_mode
    audit.record("input.check", user=user, agent=True, resource=run.id, decision="allow", method=verdict.method)
    audit.record("run.start", user=user, resource=run.id, decision="allow", question=redactor.text(h), role=ep.key)
    task = asyncio.create_task(execute_run(run, user))
    _tasks.add(task)
    _run_tasks[run.id] = task
    task.add_done_callback(_tasks.discard)
    task.add_done_callback(lambda t, r=run: _finish_cancelled(t, r))
    return {"id": run.id}


def _finish_cancelled(task: asyncio.Task, run) -> None:
    """A task stopped before it began never reaches the pipeline's own handling, so it is closed out here."""
    _run_tasks.pop(run.id, None)
    if task.cancelled() and run.status in ("queued", "running"):
        run.status, run.error = "failed", STOPPED
        run.emit("error", message=run.error)
        run.emit("status", message="Failed", final=True)
        store.persist(run)


@app.post("/api/runs/{run_id}/cancel")
async def cancel_run(run_id: str, user: dict = Depends(me)):
    """Stop a running analysis. The person who started it, or an admin, may stop it. Nothing it already queried is undone."""
    run = _run_or_404(run_id, user)
    if run.user_id != user["id"] and user["role"] != "admin":
        raise HTTPException(403, "Only the person who started this analysis can stop it.")
    task = _run_tasks.get(run.id)
    if run.status not in ("queued", "running") or task is None:
        raise HTTPException(409, "This analysis is not running.")
    audit.record("run.cancel", user=user, resource=run.id, decision="allow")
    task.cancel()
    return {"ok": True}


@app.get("/api/runs")
async def list_runs(scope: str = "mine", user: dict = Depends(me)):
    everyone = scope == "all" and user["role"] in ("admin", "reviewer")
    names = ({u["id"]: u["name"] for u in await asyncio.to_thread(appdb.get_all, appdb.users, org_id=user["org_id"])}
             if everyone else {})
    return [{"id": r.id, "hypothesis": r.hypothesis, "role": r.role, "status": r.status, "created_at": r.created_at,
             "verdict": (r.report or {}).get("verdict"), "llm_mode": r.llm_mode, "owner": names.get(r.user_id),
             "stopped": r.error == STOPPED}
            for r in store.list(None if everyone else user["id"], org_id=user["org_id"])[:100]]


def _run_or_404(run_id: str, user: dict):
    run = store.get(run_id)
    if not run or not _can_see(user, run):
        raise HTTPException(404, "Run not found")
    return run


@app.get("/api/runs/{run_id}")
async def get_run(run_id: str, after: int = 0, user: dict = Depends(me)):
    return _public(_run_or_404(run_id, user), after=after)


@app.get("/api/runs/{run_id}/audit")
async def run_audit(run_id: str, user: dict = Depends(me)):
    """The audit trail of one analysis. Whoever may open the analysis may read its trail."""
    run = _run_or_404(run_id, user)
    return {"items": await asyncio.to_thread(audit.for_run, run.id)}


@app.get("/api/runs/{run_id}/export")
async def export_run(run_id: str, user: dict = Depends(me)):
    run = _run_or_404(run_id, user)
    ep = await asyncio.to_thread(policy.effective, user)
    if not ep.actions.get("export") or "export" not in policy.ROLES[ep.key]["permissions"]:
        audit.record("run.export", user=user, resource=run.id, decision="deny")
        raise HTTPException(403, "Exporting reports is not allowed for your account.")
    if not run.report:
        raise HTTPException(404, "No finished report for this run")
    audit.record("run.export", user=user, resource=run.id, decision="allow", format="md")
    return PlainTextResponse(exports.report_markdown(run.to_dict(False)),
                             headers={"Content-Disposition": f'attachment; filename="neocortex-report-{run.id}.md"'})


# ------------------------------------------------------------------ admin: users and policy

class NewUser(BaseModel):
    email: str
    name: str = Field(min_length=1, max_length=120)
    role: str


class UserPatch(BaseModel):
    name: str | None = None
    role: str | None = None
    status: str | None = None
    policy: dict | None = None
    identities: dict | None = None


def _user_public(u: dict) -> dict:
    d = public_user(u)
    d.update(policy=policy.validate_policy(appdb.jloads(u["policy_json"])), identities=appdb.jloads(u["identities_json"]))
    return d


def _member(uid: str, actor: dict) -> dict:
    """A user of the admin's own organization. Anyone else does not exist."""
    target = appdb.get_one(appdb.users, id=uid, org_id=actor["org_id"])
    if not target:
        raise HTTPException(404, "User not found.")
    return target


@app.get("/api/admin/users")
async def users_list(user: dict = Depends(need("manage_users"))):
    rows = await asyncio.to_thread(appdb.get_all, appdb.users, appdb.users.c.created_at, org_id=user["org_id"])
    return {"users": [_user_public(u) for u in rows], "roles": policy.matrix(), "permissions": policy.PERMISSIONS,
            "email_delivery": mailer.mode()}


@app.post("/api/admin/users")
async def users_create(body: NewUser, request: Request, actor: dict = Depends(need("manage_users"))):
    """Add a person to this organization and email them a link to set their password."""
    if body.role not in policy.ROLES:
        raise HTTPException(400, "Unknown role.")
    try:
        u, invite = await asyncio.to_thread(accounts.invite, body.email, body.name, org_id=actor["org_id"], role=body.role,
                                            request_base=str(request.base_url), invited_by=actor["name"])
    except accounts.AccountError as e:
        raise _aerr(e) from e
    audit.record("user.invite", user=actor, resource=u["email"], decision="allow", role=body.role, delivery=invite["delivery"])
    return {**_user_public(u), "invite": invite}


@app.post("/api/admin/users/{uid}/send-link")
async def users_send_link(uid: str, request: Request, actor: dict = Depends(need("manage_users"))):
    """Send the invitation again, or a password reset to someone who already signed up."""
    target = _member(uid, actor)
    try:
        base = accounts.base_url(str(request.base_url))
        out = await asyncio.to_thread(accounts.send_link, target, base, invited_by=actor["name"])
    except accounts.AccountError as e:
        raise _aerr(e) from e
    audit.record("user.send_link", user=actor, resource=target["email"], decision="allow", delivery=out["delivery"])
    return out


@app.post("/api/admin/users/{uid}/invite-link")
async def users_invite_link(uid: str, request: Request, actor: dict = Depends(need("manage_users"))):
    """A fresh one-time set-password link for a pending invitation, to pass on by hand. Nothing is emailed, and an
    active account never gets one: a reset link for a live account is not something to hand to anyone."""
    target = _member(uid, actor)
    if target["status"] != "invited":
        raise HTTPException(400, "Only a pending invitation has a link to copy. Use the password reset email instead.")
    link = f"{accounts.base_url(str(request.base_url))}/set-password#token={await asyncio.to_thread(accounts.issue_token, target['id'], 'invite')}"
    audit.record("user.invite_link", user=actor, resource=target["email"], decision="allow")
    return {"link": link}


@app.patch("/api/admin/users/{uid}")
async def users_update(uid: str, body: UserPatch, actor: dict = Depends(need("manage_users"))):
    target = _member(uid, actor)
    try:
        vals, changes = accounts.member_changes(target, actor_id=actor["id"], name=body.name, role=body.role,
                                                status=body.status)
    except accounts.AccountError as e:
        raise _aerr(e) from e
    if body.policy is not None:
        try:
            clean = policy.validate_policy(body.policy)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        vals["policy_json"] = json.dumps(clean)
        changes["policy"] = {"before": appdb.jloads(target["policy_json"]), "after": clean}
    if body.identities is not None:
        ids = {}
        for cid, v in body.identities.items():
            if not connectors.get(cid):
                raise HTTPException(400, f"Unknown connector: {cid}")
            role = (v or {}).get("db_role", "").strip()
            if role and not re.match(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$", role):
                raise HTTPException(400, "Database role: letters, digits and underscores only.")
            ids[cid] = {"db_role": role}
        vals["identities_json"] = json.dumps(ids)
        changes["identities"] = ids
    if not vals:
        return _user_public(target)
    updated = accounts.apply(uid, vals)
    audit.record("policy.update" if "policy_json" in vals or "identities_json" in vals else "user.update",
                 user=actor, resource=target["email"], decision="allow", **changes)
    return _user_public(updated)


@app.get("/api/admin/users/{uid}/preview")
async def users_preview(uid: str, actor: dict = Depends(need("manage_users"))):
    target = _member(uid, actor)
    ep = await asyncio.to_thread(policy.effective, target)
    audit.record("policy.preview", user=actor, resource=target["email"], decision="info")
    return await asyncio.to_thread(policy.preview_tree, ep)


# ------------------------------------------------------------------ admin: connectors

class ConnCreate(BaseModel):
    kind: str
    name: str
    values: dict = {}
    access_mode: str = "manual"


class ConnPatch(BaseModel):
    name: str | None = None
    values: dict | None = None
    access_mode: str | None = None
    enabled: bool | None = None
    clear_secrets: list[str] | None = None


class Exposure(BaseModel):
    exposure: dict[str, list[str]]


class Approval(BaseModel):
    approved: bool
    accept_terms: bool = False


def _cerr(e: Exception) -> HTTPException:
    return HTTPException(400, str(e))


# ---- Data model: what NeoCortex infers from a warehouse and its instrumentation code -------------------------

class ReviewRelationship(BaseModel):
    status: str = Field(pattern="^(Draft|Approved|Rejected)$")


class ReviewEvent(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    meaning: str | None = Field(default=None, max_length=600)
    status: str | None = Field(default=None, pattern="^(Draft|Approved)$")


@app.get("/api/admin/model")
async def model_overview(user: dict = Depends(need("edit_dictionary"))):
    """The warehouses that can be modelled and where event code comes from. No network calls."""
    def build():
        recs = connectors.list_all()
        cls = lambda r: connectors.REGISTRY.get(r["kind"])
        warehouses = [{"id": r["id"], "name": r["name"], "kind": r["kind"], "enabled": bool(r["enabled"]),
                       "primary": connectors.is_primary(r), "tables_in_scope": len(connectors.exposure_of(r)),
                       "run": ontology.latest_run(r["id"]),
                       "model_blocked": "No model key is set." if settings.llm_mode != "live"
                       else "" if connectors.cloud_ok(r) else "Not approved for the cloud model.",
                       "sample_code": any(s["sample"] for s in ontology.code_sources(r))}
                      for r in recs if cls(r) and cls(r).category == "sql"]
        repos = [{"id": r["id"], "name": r["name"], "repo": appdb.jloads(r["config_json"]).get("repo", ""),
                  "enabled": bool(r["enabled"]), "last_test_ok": r.get("last_test_ok"),
                  "cloud_ok": connectors.cloud_ok(r)} for r in recs if cls(r) and cls(r).category == "code"]
        return {"warehouses": warehouses, "repositories": repos, "cloud_mode": settings.llm_mode == "live",
                "can_connect": "manage_connectors" in accounts.permissions(user),
                "can_approve": "approve_metrics" in accounts.permissions(user)}
    return await asyncio.to_thread(build)


@app.get("/api/admin/model/{cid}")
async def model_view(cid: str, user: dict = Depends(need("edit_dictionary"))):
    rec = _sql_connector(cid)
    return await asyncio.to_thread(ontology.view, rec)


@app.post("/api/admin/model/{cid}/infer")
async def model_infer(cid: str, user: dict = Depends(need("edit_dictionary"))):
    rec = _sql_connector(cid)
    try:
        rid = ontology.start(rec, user)
    except ontology.OntologyError as e:
        raise HTTPException(400, str(e)) from e
    audit.record("model.infer", user=user, resource=rec["name"], decision="allow", run_id=rid)
    return {"run_id": rid}


@app.put("/api/admin/model/{cid}/relationships/{rid}")
async def model_relationship(cid: str, rid: str, body: ReviewRelationship,
                             user: dict = Depends(need("edit_dictionary"))):
    rec = _sql_connector(cid)
    try:
        ontology.review_relationship(cid, rid, body.status, user["email"])
    except ontology.OntologyError as e:
        raise HTTPException(404, str(e)) from e
    audit.record("model.relationship", user=user, resource=rec["name"], decision="allow", id=rid, status=body.status)
    return {"ok": True}


@app.put("/api/admin/model/{cid}/events")
async def model_event(cid: str, body: ReviewEvent, user: dict = Depends(need("edit_dictionary"))):
    rec = _sql_connector(cid)
    try:
        ontology.review_event(cid, body.name, body.meaning, body.status, user["email"])
    except ontology.OntologyError as e:
        raise HTTPException(404, str(e)) from e
    audit.record("model.event", user=user, resource=rec["name"], decision="allow", event=body.name, status=body.status)
    return {"ok": True}


@app.post("/api/admin/model/{cid}/metrics/{mid}/value")
async def model_metric_value(cid: str, mid: str, user: dict = Depends(need("edit_dictionary"))):
    """Run a metric's formula on the warehouse now. Nothing is cached or stored."""
    rec = _sql_connector(cid)
    m = appdb.get_one(appdb.metrics_table, id=mid, org_id=user["org_id"])
    primary = await asyncio.to_thread(connectors.primary, "sql", only_usable=False)
    if m and m["sql"] and m["connector_id"] == cid and primary and primary["id"] == cid:
        # on the warehouse agents use, the result is what this person's own access allows, table or single number
        try:
            _, result = await asyncio.to_thread(metricsql.run, user, m["sql"])
        except metricsql.MetricSQLError as e:
            audit.record("model.metric_value", user=user, resource=rec["name"], decision="info", id=mid)
            raise HTTPException(400, str(e)) from e
        audit.record("model.metric_value", user=user, resource=rec["name"], decision="allow", id=mid)
        rows = result["rows"]
        if len(result["columns"]) == 1 and len(rows) == 1:
            return {"value": rows[0][0]}
        return {"value": None, **result}
    try:
        ok, value = await asyncio.to_thread(ontology.metric_value, rec, mid)
    except ontology.OntologyError as e:
        raise HTTPException(404, str(e)) from e
    audit.record("model.metric_value", user=user, resource=rec["name"], decision="allow" if ok else "info", id=mid)
    if not ok:
        raise HTTPException(400, f"The query did not run: {value}")
    return {"value": value}


@app.get("/api/admin/connectors")
async def connectors_list(request: Request, user: dict = Depends(need("manage_connectors"))):
    recs = await asyncio.to_thread(connectors.list_all)
    try:
        uri, uri_problem = oauth.redirect_uri(str(request.base_url)), ""
    except oauth.OAuthError as e:
        uri, uri_problem = "", str(e)
    return {"connectors": [connectors.public(r) for r in recs], "catalog": connectors.catalog(),
            "categories": connectors.CATEGORIES, "cloud_mode": settings.llm_mode == "live",
            "redirect_uri": uri, "redirect_problem": uri_problem}


# ---- OAuth connections -------------------------------------------------------------------------------------

def _oauth_connector(cid: str):
    rec = connectors.get(cid)
    cls = connectors.REGISTRY.get(rec["kind"]) if rec else None
    if not cls or not cls.auth:
        raise HTTPException(404, "Connector not found.")
    return rec, connectors.instance(rec)


@app.post("/api/admin/connectors/{cid}/oauth/start")
async def oauth_start(cid: str, request: Request, user: dict = Depends(need("manage_connectors"))):
    """Sign-in connectors get the vendor URL to open. Client-credentials connectors connect straight away."""
    rec, conn = _oauth_connector(cid)
    try:
        if conn.auth == "oauth_client":
            await asyncio.to_thread(oauth.connect_client, conn, user)
            connectors.forget_cached(cid)
            audit.record("connector.oauth_connected", user=user, resource=rec["name"], decision="allow", kind=rec["kind"])
            res = await asyncio.to_thread(connectors.run_test, cid)
            return {"connected": True, "test": res}
        url = await asyncio.to_thread(oauth.start, conn, user, request.cookies.get(COOKIE),
                                      oauth.redirect_uri(str(request.base_url)))
    except connectors.ConnectorError as e:
        audit.record("connector.oauth_failed", user=user, resource=rec["name"], decision="info", reason=str(e)[:200])
        raise _cerr(e) from e
    audit.record("connector.oauth_start", user=user, resource=rec["name"], decision="allow", kind=rec["kind"])
    return {"url": url}


@app.post("/api/admin/connectors/{cid}/oauth/disconnect")
async def oauth_disconnect(cid: str, user: dict = Depends(need("manage_connectors"))):
    rec, conn = _oauth_connector(cid)
    message = await asyncio.to_thread(oauth.disconnect, conn)
    connectors.forget_cached(cid)
    audit.record("connector.oauth_disconnect", user=user, resource=rec["name"], decision="allow", detail=message)
    return {"message": message, "connector": connectors.public(connectors.get(cid))}


def _back(result: str, cid: str = "") -> RedirectResponse:
    query = f"oauth={result}" + (f"&cid={cid}" if cid else "")
    return RedirectResponse(f"/admin?{query}#connectors", status_code=303)


@app.get(oauth.CALLBACK_PATH)
async def oauth_callback(request: Request, state: str = "", code: str = "", error: str = ""):
    """Where the vendor sends the browser after sign-in. Not under /api, so it checks the session itself.
    The address it redirects to carries only a fixed result word, never anything from the vendor."""
    token = request.cookies.get(COOKIE)
    user = await asyncio.to_thread(security.user_for_token, token)
    if not user or "manage_connectors" not in accounts.permissions(user):
        return _back("signin")
    with tenancy.use(user["org_id"]):
        return await _finish_oauth(user, token, state, code, error)


async def _finish_oauth(user: dict, token: str, state: str, code: str, error: str) -> RedirectResponse:
    cid = ""
    try:
        pending = await asyncio.to_thread(oauth.take_pending, state, user, token)
        cid = pending["connector_id"]
        rec, conn = _oauth_connector(cid)
        if error or not code:
            raise oauth.OAuthError("The sign-in was not approved.", "denied")
        await asyncio.to_thread(oauth.finish, conn, pending, code, user)
    except (connectors.ConnectorError, HTTPException) as e:
        reason = getattr(e, "code", "failed")
        audit.record("connector.oauth_failed", user=user, resource=cid, decision="info", reason=reason)
        return _back(reason if reason in ("denied", "expired", "wrong_session", "changed", "invalid_grant",
                                          "invalid_client", "invalid_scope") else "failed", cid)
    connectors.forget_cached(cid)
    audit.record("connector.oauth_connected", user=user, resource=rec["name"], decision="allow", kind=rec["kind"])
    await asyncio.to_thread(connectors.run_test, cid)
    return _back("connected", cid)


@app.post("/api/admin/connectors")
async def connectors_create(body: ConnCreate, user: dict = Depends(need("manage_connectors"))):
    try:
        rec = await asyncio.to_thread(connectors.create, body.kind, body.name, body.values, body.access_mode, user)
    except connectors.ConnectorError as e:
        raise _cerr(e) from e
    audit.record("connector.create", user=user, resource=rec["name"], decision="allow", kind=rec["kind"],
                 access_mode=rec["access_mode"], fields_set=sorted(body.values))
    return connectors.public(rec)


@app.patch("/api/admin/connectors/{cid}")
async def connectors_update(cid: str, body: ConnPatch, user: dict = Depends(need("manage_connectors"))):
    rec = connectors.get(cid)
    if not rec:
        raise HTTPException(404, "Connector not found.")
    try:
        if body.enabled is not None:
            rec = connectors.set_enabled(cid, body.enabled)
            audit.record("connector.enable" if body.enabled else "connector.disable", user=user, resource=rec["name"], decision="allow")
        if any(x is not None for x in (body.name, body.values, body.access_mode, body.clear_secrets)):
            rec = await asyncio.to_thread(connectors.edit, cid, name=body.name, values=body.values,
                                          access_mode=body.access_mode, clear_secrets=body.clear_secrets)
            rotated = sorted(k for k in (body.values or {}) if k in {f.name for f in connectors.REGISTRY[rec["kind"]].fields if f.secret})
            audit.record("connector.update", user=user, resource=rec["name"], decision="allow",
                         fields=sorted(body.values or {}), secrets_rotated=rotated, secrets_revoked=body.clear_secrets or [],
                         access_mode=body.access_mode)
    except connectors.ConnectorError as e:
        raise _cerr(e) from e
    return connectors.public(rec)


@app.delete("/api/admin/connectors/{cid}")
async def connectors_delete(cid: str, user: dict = Depends(need("manage_connectors"))):
    rec = connectors.get(cid)
    if not rec:
        raise HTTPException(404, "Connector not found.")
    connectors.delete(cid)
    knowledge.delete_connector_entries(cid)
    drafting.delete_connector(cid)
    ontology.delete_connector(cid)
    audit.record("connector.delete", user=user, resource=rec["name"], decision="allow", kind=rec["kind"])
    return {"ok": True}


@app.post("/api/admin/connectors/{cid}/test")
async def connectors_test(cid: str, user: dict = Depends(need("manage_connectors"))):
    try:
        res = await asyncio.to_thread(connectors.run_test, cid)
    except connectors.ConnectorError as e:
        raise HTTPException(404, str(e)) from e
    audit.record("connector.test", user=user, resource=connectors.get(cid)["name"], decision="allow" if res["ok"] else "info",
                 ok=res["ok"], detail=res["detail"][:200])
    return {**res, "connector": connectors.public(connectors.get(cid))}


@app.get("/api/admin/connectors/{cid}/schema")
async def connectors_schema(cid: str, refresh: bool = False, user: dict = Depends(need("manage_connectors"))):
    rec = connectors.get(cid)
    if not rec:
        raise HTTPException(404, "Connector not found.")
    try:
        sch = await asyncio.to_thread(connectors.schema_of, rec, refresh)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"Could not read the schema: {str(e).splitlines()[0][:200]}") from e
    return {"schema": sch, "exposure": appdb.jloads(rec["exposure_json"])}


@app.put("/api/admin/connectors/{cid}/exposure")
async def connectors_exposure(cid: str, body: Exposure, user: dict = Depends(need("manage_connectors"))):
    try:
        rec = await asyncio.to_thread(connectors.set_exposure, cid, body.exposure)
    except connectors.ConnectorError as e:
        raise _cerr(e) from e
    audit.record("connector.exposure", user=user, resource=rec["name"], decision="allow",
                 tables=len(body.exposure), columns=sum(len(v) for v in body.exposure.values()))
    return connectors.public(rec)


@app.post("/api/admin/connectors/{cid}/cloud-approval")
async def connectors_approval(cid: str, body: Approval, user: dict = Depends(need("manage_connectors"))):
    rec = connectors.get(cid)
    if not rec:
        raise HTTPException(404, "Connector not found.")
    if body.approved and not body.accept_terms:
        raise HTTPException(400, "Read and accept the data-flow terms first.")
    rec = connectors.set_cloud_approval(cid, body.approved)
    audit.record("connector.cloud_approval", user=user, resource=rec["name"], decision="allow", approved=body.approved)
    return connectors.public(rec)


# ------------------------------------------------------------------ admin: audit and dictionary

@app.get("/api/admin/audit")
async def audit_list(user: dict = Depends(need("view_audit")), limit: int = 50, offset: int = 0, who: str = "",
                     action: str = "", decision: str = "", q: str = ""):
    return await asyncio.to_thread(lambda: audit.query(min(limit, 200), offset, user=who or None, action=action or None,
                                                       decision=decision or None, text=q or None))


@app.get("/api/admin/audit/export.csv")
async def audit_export(user: dict = Depends(need("view_audit")), who: str = "", action: str = "", decision: str = "", q: str = ""):
    csv_text = await asyncio.to_thread(lambda: audit.export_csv(user=who or None, action=action or None,
                                                                decision=decision or None, text=q or None))
    audit.record("audit.export", user=user, decision="allow")
    return PlainTextResponse(csv_text, media_type="text/csv", headers={"Content-Disposition": 'attachment; filename="neocortex-audit.csv"'})


@app.get("/api/admin/audit/verify")
async def audit_verify(user: dict = Depends(need("view_audit"))):
    return await asyncio.to_thread(audit.verify)


# ---- data dictionary: warehouses, schemas, tables (default deny scope) -------------------------------------

def _kerr(e: Exception) -> HTTPException:
    return HTTPException(400, str(e))


def _sql_connector(cid: str) -> dict:
    rec = connectors.get(cid)
    if not rec or not connectors.REGISTRY.get(rec["kind"]) or connectors.REGISTRY[rec["kind"]].category != "sql":
        raise HTTPException(404, "Warehouse not found.")
    return rec


@app.get("/api/admin/dictionary/warehouses")
async def dictionary_warehouses(user: dict = Depends(need("edit_dictionary"))):
    """Every connected SQL warehouse. No network calls: this is the switcher at the top of the page."""
    def build():
        out = []
        for r in connectors.list_all():
            cls = connectors.REGISTRY.get(r["kind"])
            if not cls or cls.category != "sql":
                continue
            exp_ = connectors.exposure_of(r)
            out.append({"id": r["id"], "name": r["name"], "label": cls.label, "enabled": bool(r["enabled"]),
                        "primary": connectors.is_primary(r), "home_schema": connectors.home_schema(r),
                        "synthetic": connectors.is_synthetic(r), "tables_in_scope": len(exp_),
                        "last_test_ok": r.get("last_test_ok")})
        return out
    return {"warehouses": await asyncio.to_thread(build)}


@app.get("/api/admin/dictionary/{cid}")
async def dictionary_view(cid: str, refresh: bool = False, user: dict = Depends(need("edit_dictionary"))):
    """One warehouse: every schema and table it can see, what is in scope, and the dictionary text for each table."""
    rec = _sql_connector(cid)

    def build():
        cat = connectors.catalog_of(rec, refresh)
        home = connectors.home_schema(rec)
        scope = {(i["schema"], i["table"]): i["columns"] for i in connectors.selection_of(rec)}   # the ticks
        patterns = connectors.exclude_patterns(rec)
        chosen_by_name = {t: s for (s, t) in scope}
        entries = knowledge.table_entries(cid)
        inferred = {(c["schema_name"], c["table_name"], c["column_name"]): c
                    for c in appdb.get_all(appdb.onto_columns, connector_id=cid)}
        drafts = {(d["schema"], d["table"]): d for d in drafting.pending("table", cid)}
        uploads: dict[str, list] = {}
        for d in drafting.documents("dictionary", cid):
            uploads.setdefault(d["table_ref"], []).append(d)
        blocked = ("This warehouse is disabled." if not rec["enabled"]
                   else "Needs a model key, which is not set up here yet." if settings.llm_mode != "live"
                   else "" if connectors.cloud_ok(rec) else "Not approved for the cloud model. Approve it under Connections.")
        schemas, tables = [], []
        for sch in sorted(cat, key=lambda x: (x != home, x)):
            n_in = 0
            for tbl, cols in sorted(cat[sch].items()):
                exposed = scope.get((sch, tbl))
                shadow = chosen_by_name.get(tbl) if exposed is None and chosen_by_name.get(tbl) not in (None, sch) else None
                e = entries.get((sch, tbl)) or {}
                excluded = connectors.excluded_by(patterns, sch, tbl)
                in_scope = exposed is not None and not excluded
                n_in += 1 if in_scope else 0
                tables.append({
                    "schema": sch, "name": tbl, "in_scope": in_scope, "selected": exposed is not None,
                    "excluded_by": excluded, "name_taken_by": shadow,
                    "description": e.get("description", ""), "status": e.get("status", "Draft") if e else "Undocumented",
                    "documented": bool(e), "suggestion": drafts.get((sch, tbl)),
                    "documents": uploads.get(drafting.table_ref(sch, tbl), []), "updated_at": e.get("updated_at"), "updated_by": e.get("updated_by"),
                    "columns": [{"name": c["name"], "type": c["type"], "in_scope": exposed is not None and c["name"] in exposed,
                                 "business_name": (inferred.get((sch, tbl, c["name"])) or {}).get("business_name", ""),
                                 "semantic_type": (inferred.get((sch, tbl, c["name"])) or {}).get("semantic_type", ""),
                                 "description": (e.get("columns", {}).get(c["name"]) or {}).get("description", ""),
                                 "pii": bool((e.get("columns", {}).get(c["name"]) or {}).get("pii"))} for c in cols]})
            schemas.append({"name": sch, "home": sch == home, "tables": len(cat[sch]), "in_scope": n_in})
        return {"warehouse": {"id": rec["id"], "name": rec["name"], "kind": rec["kind"], "enabled": bool(rec["enabled"]),
                              "primary": connectors.is_primary(rec), "home_schema": home,
                              "access_mode": rec["access_mode"], "synthetic": connectors.is_synthetic(rec)},
                "schemas": schemas, "tables": tables, "sample_blocked": blocked, "exclude": patterns,
                "can_scope": "manage_connectors" in accounts.permissions(user)}
    try:
        return await asyncio.to_thread(build)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"Could not read this warehouse: {str(e).splitlines()[0][:200] if str(e) else type(e).__name__}") from e


class ScopeItem(BaseModel):
    schema_name: str
    table: str
    columns: list[str] | None = None        # None = every column


class ScopeBody(BaseModel):
    tables: list[ScopeItem]
    exclude: list[str] | None = None        # regular expressions; None keeps the current ones


class PatternBody(BaseModel):
    exclude: list[str]


@app.post("/api/admin/dictionary/{cid}/exclusions/preview")
async def dictionary_exclusions_preview(cid: str, body: PatternBody, user: dict = Depends(need("edit_dictionary"))):
    """Which tables these patterns would hide. Nothing is saved."""
    rec = _sql_connector(cid)

    def build():
        patterns = connectors.clean_patterns(body.exclude)
        return [{"schema": s, "table": t} for s, tables in sorted(connectors.catalog_of(rec).items())
                for t in sorted(tables) if connectors.excluded_by(patterns, s, t)]
    try:
        return {"matches": await asyncio.to_thread(build)}
    except connectors.ConnectorError as e:
        raise _cerr(e) from e
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"Could not read this warehouse: {str(e).splitlines()[0][:200]}") from e


@app.put("/api/admin/dictionary/{cid}/scope")
async def dictionary_scope(cid: str, body: ScopeBody, user: dict = Depends(need("manage_connectors"))):
    """Choose the schema x table combinations (and columns) agents may use. Everything else stays invisible."""
    rec = _sql_connector(cid)
    try:
        rec = await asyncio.to_thread(connectors.set_scope, cid, [
            {"schema": i.schema_name, "table": i.table, "columns": i.columns} for i in body.tables], body.exclude)
    except connectors.ConnectorError as e:
        raise _cerr(e) from e
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"Could not read this warehouse: {str(e).splitlines()[0][:200]}") from e
    audit.record("connector.scope", user=user, resource=rec["name"], decision="allow", tables=len(body.tables),
                 schemas=sorted({i.schema_name for i in body.tables}),
                 excluded=connectors.exclude_patterns(rec))
    return connectors.public(rec)


class ColumnNote(BaseModel):
    description: str = ""
    pii: bool = False


class TableNote(BaseModel):
    description: str = ""
    status: str = "Draft"
    columns: dict[str, ColumnNote] = {}


@app.put("/api/admin/dictionary/{cid}/tables/{schema_name}/{table}")
async def dictionary_save_table(cid: str, schema_name: str, table: str, body: TableNote,
                                user: dict = Depends(need("edit_dictionary"))):
    rec = _sql_connector(cid)
    cat = await asyncio.to_thread(connectors.catalog_of, rec)
    if table not in cat.get(schema_name, {}):
        raise HTTPException(404, "That table was not found in this warehouse. Refresh and try again.")
    valid = {c["name"] for c in cat[schema_name][table]}
    unknown = [c for c in body.columns if c not in valid]
    if unknown:
        raise HTTPException(400, f"Unknown column(s): {', '.join(unknown)}")
    try:
        entry = await asyncio.to_thread(
            knowledge.save_table, cid, schema_name, table, description=body.description, status=body.status,
            columns={k: v.model_dump() for k, v in body.columns.items()}, user_email=user["email"])
    except knowledge.KnowledgeError as e:
        raise _kerr(e) from e
    audit.record("dictionary.save", user=user, resource=f"{rec['name']}:{schema_name}.{table}", decision="allow",
                 status=body.status, columns=len(body.columns))
    return entry


@app.post("/api/admin/connectors/{cid}/primary")
async def connectors_primary(cid: str, user: dict = Depends(need("manage_connectors"))):
    """Choose which connected warehouse agents analyse. One per category: today agents use one warehouse per run."""
    try:
        rec = await asyncio.to_thread(connectors.set_primary, cid)
    except connectors.ConnectorError as e:
        raise _cerr(e) from e
    audit.record("connector.primary", user=user, resource=rec["name"], decision="allow")
    return connectors.public(rec)


# ---- metric definitions by business area -------------------------------------------------------------------

def _can_approve(user: dict) -> bool:
    return "approve_metrics" in accounts.permissions(user)


class AreaBody(BaseModel):
    name: str | None = None
    description: str | None = None


class MetricBody(BaseModel):
    area_id: str | None = None
    name: str | None = None
    definition: str | None = None
    status: str | None = None
    owner: str | None = None
    grain: str | None = None
    caveat: str | None = None
    sql: str | None = None           # the person's own reference query; empty removes it
    area: str | None = None          # only used when approving a draft, where the area may be new


@app.get("/api/admin/metrics")
async def metrics_list(user: dict = Depends(need("edit_dictionary"))):
    return await asyncio.to_thread(lambda: {
        "areas": knowledge.list_areas(), "can_approve": _can_approve(user), "statuses": list(knowledge.STATUSES),
        "suggestions": drafting.pending("metric"), "documents": drafting.documents("metrics")})


@app.post("/api/admin/metrics/areas")
async def metrics_area_create(body: AreaBody, user: dict = Depends(need("edit_dictionary"))):
    try:
        a = await asyncio.to_thread(knowledge.create_area, body.name or "", body.description or "", user["email"])
    except knowledge.KnowledgeError as e:
        raise _kerr(e) from e
    audit.record("metric_area.create", user=user, resource=a["name"], decision="allow")
    return a


@app.patch("/api/admin/metrics/areas/{aid}")
async def metrics_area_update(aid: str, body: AreaBody, user: dict = Depends(need("edit_dictionary"))):
    try:
        a = await asyncio.to_thread(knowledge.update_area, aid, name=body.name, description=body.description)
    except knowledge.KnowledgeError as e:
        raise _kerr(e) from e
    audit.record("metric_area.update", user=user, resource=a["name"], decision="allow")
    return a


@app.delete("/api/admin/metrics/areas/{aid}")
async def metrics_area_delete(aid: str, user: dict = Depends(need("edit_dictionary"))):
    a = appdb.get_one(appdb.metric_areas, id=aid, org_id=user["org_id"])
    try:
        await asyncio.to_thread(knowledge.delete_area, aid)
    except knowledge.KnowledgeError as e:
        raise _kerr(e) from e
    audit.record("metric_area.delete", user=user, resource=a["name"] if a else aid, decision="allow")
    return {"ok": True}


async def _checked_metric_fields(body: MetricBody, user: dict, stored: str = "") -> dict:
    """The fields to save. New or changed SQL is run once, so mistakes show up now and not in an analysis."""
    fields = body.model_dump(exclude={"area"}, exclude_none=True)
    q = (fields.get("sql") or "").strip()
    if "sql" in fields and q == stored:
        del fields["sql"]
    elif q:
        fields["connector_id"], _ = await asyncio.to_thread(metricsql.run, user, q)
    return fields


@app.post("/api/admin/metrics")
async def metrics_create(body: MetricBody, user: dict = Depends(need("edit_dictionary"))):
    try:
        fields = await _checked_metric_fields(body, user)
        fields.pop("area_id", None)
        m = await asyncio.to_thread(knowledge.create_metric, body.area_id or "", fields,
                                    user_email=user["email"], can_approve=_can_approve(user))
    except metricsql.MetricSQLError as e:
        raise HTTPException(400, str(e)) from e
    except knowledge.KnowledgeError as e:
        raise _kerr(e) from e
    audit.record("metric.create", user=user, resource=m["name"], decision="allow", status=m["status"])
    return m


@app.patch("/api/admin/metrics/{mid}")
async def metrics_update(mid: str, body: MetricBody, user: dict = Depends(need("edit_dictionary"))):
    try:
        old = appdb.get_one(appdb.metrics_table, id=mid, org_id=user["org_id"])
        if not old:
            raise knowledge.KnowledgeError("Metric not found.")
        fields = await _checked_metric_fields(body, user, old["sql"] or "")
        m = await asyncio.to_thread(knowledge.update_metric, mid, fields,
                                    user_email=user["email"], can_approve=_can_approve(user))
    except metricsql.MetricSQLError as e:
        raise HTTPException(400, str(e)) from e
    except knowledge.KnowledgeError as e:
        raise _kerr(e) from e
    audit.record("metric.update", user=user, resource=m["name"], decision="allow", status=m["status"])
    return m


@app.delete("/api/admin/metrics/{mid}")
async def metrics_delete(mid: str, user: dict = Depends(need("edit_dictionary"))):
    try:
        m = await asyncio.to_thread(knowledge.delete_metric, mid)
    except knowledge.KnowledgeError as e:
        raise _kerr(e) from e
    audit.record("metric.delete", user=user, resource=m["name"], decision="allow")
    return {"ok": True}


# ---- uploaded documents and the drafts made from them ------------------------------------------------------

_parse_lock = asyncio.Lock()     # one large file in memory at a time


async def _read_upload(request: Request, file: UploadFile) -> tuple[documents.Document, int]:
    name = re.sub(r"[\x00-\x1f]", "", (file.filename or "upload").replace("\\", "/").rsplit("/", 1)[-1])[:200]
    async with _parse_lock:
        data = await file.read(documents.MAX_BYTES + 1)
        try:
            return await asyncio.to_thread(documents.read, name, data), len(data)
        except documents.DocumentError as e:
            raise HTTPException(400, str(e)) from e


async def _dictionary_table(cid: str, schema_name: str, table: str) -> tuple[dict, dict]:
    """A dictionary can only be drafted for a table that is in a connected warehouse right now."""
    rec = _sql_connector(cid)
    if not rec["enabled"]:
        raise HTTPException(400, "This warehouse is disabled. Enable it under Connections first.")
    try:
        cat = await asyncio.to_thread(connectors.catalog_of, rec, True)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"Could not read this warehouse: {str(e).splitlines()[0][:200] if str(e) else type(e).__name__}") from e
    if table not in cat.get(schema_name, {}):
        raise HTTPException(404, "That table was not found in this warehouse. Refresh and try again.")
    return rec, cat


@app.post("/api/admin/dictionary/{cid}/tables/{schema_name}/{table}/documents")
async def dictionary_upload(cid: str, schema_name: str, table: str, request: Request, file: UploadFile,
                            user: dict = Depends(need("edit_dictionary"))):
    """Draft one table's dictionary from a file: a data dictionary, a document, or an export of the table."""
    rec, cat = await _dictionary_table(cid, schema_name, table)
    doc, size = await _read_upload(request, file)
    try:
        out = await drafting.draft_table(rec, cat, schema_name, table, doc, size, user)
    except drafting.DraftError as e:
        raise HTTPException(400, str(e)) from e
    audit.record("dictionary.upload", user=user, resource=f"{rec['name']}:{schema_name}.{table}:{doc.name}",
                 decision="allow", bytes=size, drafted=out["drafted"])
    return out


@app.post("/api/admin/dictionary/{cid}/tables/{schema_name}/{table}/sample-draft")
async def dictionary_sample(cid: str, schema_name: str, table: str, user: dict = Depends(need("edit_dictionary"))):
    """Draft one table's dictionary from a sample of its rows, read with a SELECT query."""
    rec, cat = await _dictionary_table(cid, schema_name, table)
    try:
        out = await drafting.draft_from_sample(rec, cat, schema_name, table, user)
    except drafting.DraftError as e:
        audit.record("dictionary.sample", user=user, resource=f"{rec['name']}:{schema_name}.{table}", decision="info",
                     reason=str(e)[:300])
        raise HTTPException(400, str(e)) from e
    audit.record("dictionary.sample", user=user, resource=f"{rec['name']}:{schema_name}.{table}", decision="allow",
                 drafted=out["drafted"])
    return out


@app.post("/api/admin/metrics/documents")
async def metrics_upload(request: Request, file: UploadFile, user: dict = Depends(need("edit_dictionary"))):
    """Read documents that explain how metrics are calculated and draft definitions for approval."""
    doc, size = await _read_upload(request, file)
    try:
        out = await drafting.draft_metrics(doc, size, user)
    except drafting.DraftError as e:
        raise HTTPException(400, str(e)) from e
    audit.record("metric.upload", user=user, resource=doc.name, decision="allow", bytes=size, drafted=out["drafted"])
    return out


@app.delete("/api/admin/documents/{doc_id}")
async def documents_delete(doc_id: str, user: dict = Depends(need("edit_dictionary"))):
    try:
        d = await asyncio.to_thread(drafting.delete_document, doc_id)
    except drafting.DraftError as e:
        raise HTTPException(404, str(e)) from e
    audit.record("document.delete", user=user, resource=d["filename"], decision="allow", kind=d["kind"])
    return {"ok": True}


@app.post("/api/admin/suggestions/{sid}/accept-table")
async def suggestion_accept_table(sid: str, body: TableNote, user: dict = Depends(need("edit_dictionary"))):
    """Approve a dictionary draft, with whatever the reviewer changed."""
    try:
        s = drafting.get_suggestion(sid, "table")
    except drafting.DraftError as e:
        raise HTTPException(404, str(e)) from e
    body.status = "Approved"
    entry = await dictionary_save_table(s["connector_id"], s["payload"]["schema"], s["payload"]["table"], body, user)
    drafting.remove_suggestion(sid)
    return entry


@app.post("/api/admin/suggestions/{sid}/accept-metric")
async def suggestion_accept_metric(sid: str, body: MetricBody, user: dict = Depends(need("edit_dictionary"))):
    try:
        m = await asyncio.to_thread(
            drafting.accept_metric, sid,
            {**body.model_dump(exclude={"area_id", "status", "sql"}, exclude_none=True)},
            user_email=user["email"], can_approve=_can_approve(user))
    except (drafting.DraftError, knowledge.KnowledgeError) as e:
        raise HTTPException(400, str(e)) from e
    audit.record("metric.approve_draft", user=user, resource=m["name"], decision="allow", status=m["status"])
    return m


@app.delete("/api/admin/suggestions/{sid}")
async def suggestion_reject(sid: str, user: dict = Depends(need("edit_dictionary"))):
    r = appdb.get_one(appdb.suggestions, id=sid, org_id=user["org_id"])
    if not r:
        raise HTTPException(404, "That draft no longer exists.")
    drafting.remove_suggestion(sid)
    audit.record("draft.reject", user=user, resource=r["key"], decision="allow", kind=r["kind"])
    return {"ok": True}


# ------------------------------------------------------------------ static UI

# The Ask workspace is a React app (source in web/, built into static/ask/ and committed, so deploying needs no Node).
ASK_PAGE = STATIC / "ask" / "index.html"


@app.get("/")
async def index():
    return FileResponse(ASK_PAGE)


@app.get("/admin")
async def admin_page():
    return FileResponse(STATIC / "admin.html")


@app.get("/set-password")
async def set_password_page():
    return FileResponse(ASK_PAGE)


@app.get("/internal")
async def internal_page():
    return FileResponse(STATIC / "internal.html")     # the page is empty without a NeoCortex team session


app.mount("/static", StaticFiles(directory=STATIC), name="static")
