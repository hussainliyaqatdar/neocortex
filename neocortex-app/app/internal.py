"""The internal panel's API, for NeoCortex's own team only: organizations and their users, the team itself,
agent prompts, traces and evals.

The middleware already answers 404 to anyone without a team session. The dependency here says so again, so a route
moved elsewhere stays closed. Team members see how analyses ran (status, scores, cost, trace), not their reports."""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from . import accounts, appdb, audit, evalsuite, mailer, orgs, policy, prompts, scorers, spike, tracing
from .config import settings
from .pipeline import prompts_label
from .redact import redactor
from .runs import cost_usd, now_iso, store


def staff(request: Request) -> dict:
    u = getattr(request.state, "user", None)
    if not u or not u.get("is_staff"):
        raise HTTPException(404, "Not found")
    return u


router = APIRouter(prefix="/api/internal", dependencies=[Depends(staff)])
_spike_cache: dict = {"results": None, "at": None}


def _fail(e: Exception) -> HTTPException:
    return HTTPException(getattr(e, "status", 400), str(e))


def _org_or_404(oid: str) -> dict:
    org = orgs.get(oid)
    if not org:
        raise HTTPException(404, "Organization not found.")
    return org


def _person(uid: str, **where) -> dict:
    u = appdb.get_one(appdb.users, id=uid, **where)
    if not u:
        raise HTTPException(404, "User not found.")
    return u


def _roles() -> list[dict]:
    return [{"key": r["key"], "label": r["label"], "description": r["description"]} for r in policy.matrix()]


# ------------------------------------------------------------------ organizations

class NewOrg(BaseModel):
    name: str
    demo_data: bool = False
    admin_name: str = ""
    admin_email: str = ""


class OrgPatch(BaseModel):
    name: str


class Invite(BaseModel):
    email: str
    name: str = Field(min_length=1, max_length=120)
    role: str = "pm"


class MemberPatch(BaseModel):
    name: str | None = None
    role: str | None = None
    status: str | None = None


def _org_row(o: dict, users: list[dict], connected: list[dict]) -> dict:
    mine = [u for u in users if u["org_id"] == o["id"]]
    return {"id": o["id"], "name": o["name"], "default": o["id"] == orgs.default_id(),
            "created_at": o["created_at"].isoformat() if o["created_at"] else None,
            "users": len(mine), "admins": sum(u["role"] == "admin" and u["status"] != "disabled" for u in mine),
            "connectors": sum(c["org_id"] == o["id"] for c in connected),
            "analyses": len(store.list(org_id=o["id"]))}


@router.get("/orgs")
async def org_list():
    def build():
        users, connected = appdb.get_all(appdb.users), appdb.get_all(appdb.connectors)
        return {"orgs": [_org_row(o, users, connected) for o in orgs.list_all()],
                "demo_data_available": orgs.demo_data_available(), "email_delivery": mailer.mode()}
    return await asyncio.to_thread(build)


@router.post("/orgs")
async def org_create(body: NewOrg, request: Request, actor: dict = Depends(staff)):
    """Create an organization, and optionally give it the demo data and invite its first admin."""
    wants_admin = bool(body.admin_email.strip() or body.admin_name.strip())
    if body.demo_data and not orgs.demo_data_available():
        raise HTTPException(400, "Demo data is not available on this deployment.")
    try:
        if wants_admin:                       # checked before anything is created
            email = accounts.clean_email(body.admin_email)
            accounts.clean_name(body.admin_name)
            accounts.base_url(str(request.base_url))
            if appdb.get_one(appdb.users, email=email):
                raise accounts.AccountError("That email already has a NeoCortex account.", 409)
        org = await asyncio.to_thread(orgs.create, body.name, actor["email"])
    except (orgs.OrgError, accounts.AccountError) as e:
        raise _fail(e) from e
    audit.record("org.create", user=actor, resource=org["name"], decision="allow", org_id=org["id"],
                 demo_data=body.demo_data)
    if body.demo_data:
        await asyncio.to_thread(orgs.add_demo_data, org["id"])
    out: dict = {"id": org["id"], "name": org["name"]}
    if wants_admin:
        out["invite"] = (await _invite(request, actor, org["id"], body.admin_email, body.admin_name, "admin"))["invite"]
    return out


@router.patch("/orgs/{oid}")
async def org_rename(oid: str, body: OrgPatch, actor: dict = Depends(staff)):
    before = _org_or_404(oid)["name"]
    try:
        org = await asyncio.to_thread(orgs.rename, oid, body.name)
    except orgs.OrgError as e:
        raise _fail(e) from e
    audit.record("org.rename", user=actor, resource=org["name"], decision="allow", org_id=oid, before=before)
    return {"id": oid, "name": org["name"]}


@router.get("/orgs/{oid}")
async def org_detail(oid: str):
    org = _org_or_404(oid)
    users = await asyncio.to_thread(appdb.get_all, appdb.users, appdb.users.c.created_at, org_id=oid)
    return {"org": {"id": oid, "name": org["name"]}, "users": [accounts.public(u) for u in users], "roles": _roles(),
            "email_delivery": mailer.mode()}


async def _invite(request: Request, actor: dict, org_id: str | None, email: str, name: str, role: str) -> dict:
    try:
        u, invite = await asyncio.to_thread(accounts.invite, email, name, org_id=org_id, role=role,
                                            request_base=str(request.base_url), invited_by=actor["name"])
    except accounts.AccountError as e:
        raise _fail(e) from e
    audit.record("user.invite", user=actor, resource=u["email"], decision="allow", org_id=org_id, role=u["role"],
                 delivery=invite["delivery"])
    return {**accounts.public(u), "invite": invite}


async def _send_link(request: Request, actor: dict, target: dict) -> dict:
    try:
        base = accounts.base_url(str(request.base_url))
        out = await asyncio.to_thread(accounts.send_link, target, base, invited_by=actor["name"])
    except accounts.AccountError as e:
        raise _fail(e) from e
    audit.record("user.send_link", user=actor, resource=target["email"], decision="allow", org_id=target["org_id"],
                 delivery=out["delivery"])
    return out


async def _invite_link(request: Request, actor: dict, target: dict) -> dict:
    """A fresh one-time link for a pending invitation, to pass on by hand. Nothing is emailed."""
    if target["status"] != "invited":
        raise HTTPException(400, "Only a pending invitation has a link to copy. Use the password reset email instead.")
    base = accounts.base_url(str(request.base_url))
    link = f"{base}/set-password#token={await asyncio.to_thread(accounts.issue_token, target['id'], 'invite')}"
    audit.record("user.invite_link", user=actor, resource=target["email"], decision="allow", org_id=target["org_id"])
    return {"link": link}


def _change(actor: dict, target: dict, body: MemberPatch) -> dict:
    try:
        vals, changes = accounts.member_changes(target, actor_id=actor["id"], name=body.name, role=body.role,
                                                status=body.status)
    except accounts.AccountError as e:
        raise _fail(e) from e
    if not vals:
        return accounts.public(target)
    updated = accounts.apply(target["id"], vals)
    audit.record("user.update", user=actor, resource=target["email"], decision="allow", org_id=target["org_id"], **changes)
    return accounts.public(updated)


@router.post("/orgs/{oid}/users")
async def org_invite(oid: str, body: Invite, request: Request, actor: dict = Depends(staff)):
    _org_or_404(oid)
    if body.role not in policy.ROLES:
        raise HTTPException(400, "Unknown role.")
    return await _invite(request, actor, oid, body.email, body.name, body.role)


@router.patch("/orgs/{oid}/users/{uid}")
async def org_member_update(oid: str, uid: str, body: MemberPatch, actor: dict = Depends(staff)):
    return _change(actor, _person(uid, org_id=oid), body)


@router.post("/orgs/{oid}/users/{uid}/send-link")
async def org_member_link(oid: str, uid: str, request: Request, actor: dict = Depends(staff)):
    return await _send_link(request, actor, _person(uid, org_id=oid))


@router.post("/orgs/{oid}/users/{uid}/invite-link")
async def org_member_invite_link(oid: str, uid: str, request: Request, actor: dict = Depends(staff)):
    return await _invite_link(request, actor, _person(uid, org_id=oid))


# ------------------------------------------------------------------ the internal team

@router.get("/team")
async def team_list():
    users = await asyncio.to_thread(appdb.get_all, appdb.users, appdb.users.c.created_at, is_staff=True)
    return {"users": [accounts.public(u) for u in users], "email_delivery": mailer.mode()}


@router.post("/team")
async def team_invite(body: Invite, request: Request, actor: dict = Depends(staff)):
    return await _invite(request, actor, None, body.email, body.name, accounts.INTERNAL_ROLE)


@router.patch("/team/{uid}")
async def team_update(uid: str, body: MemberPatch, actor: dict = Depends(staff)):
    body.role = None
    return _change(actor, _person(uid, is_staff=True), body)


@router.post("/team/{uid}/send-link")
async def team_link(uid: str, request: Request, actor: dict = Depends(staff)):
    return await _send_link(request, actor, _person(uid, is_staff=True))


@router.post("/team/{uid}/invite-link")
async def team_invite_link(uid: str, request: Request, actor: dict = Depends(staff)):
    return await _invite_link(request, actor, _person(uid, is_staff=True))


# ------------------------------------------------------------------ agent prompts

class PromptEdit(BaseModel):
    body: str
    note: str = ""
    base_version: int


class PromptUse(BaseModel):
    version: int
    base_version: int


@router.get("/prompts")
async def prompt_list():
    return {"prompts": await asyncio.to_thread(prompts.listing), "max_chars": prompts.MAX_CHARS,
            "live": settings.llm_mode == "live"}


@router.get("/prompts/{key}/history")
async def prompt_history(key: str):
    try:
        return {"versions": await asyncio.to_thread(prompts.history, key)}
    except prompts.PromptError as e:
        raise _fail(e) from e


@router.put("/prompts/{key}")
async def prompt_save(key: str, body: PromptEdit, actor: dict = Depends(staff)):
    try:
        out = await asyncio.to_thread(prompts.save, key, body.body, body.note, actor["email"], body.base_version)
    except prompts.PromptError as e:
        raise _fail(e) from e
    audit.record("prompt.update", user=actor, resource=key, decision="allow", version=out["version"], note=out["note"])
    return out


@router.post("/prompts/{key}/use")
async def prompt_use(key: str, body: PromptUse, actor: dict = Depends(staff)):
    """Make an earlier version active again. Version 0 is the built-in text."""
    try:
        out = await asyncio.to_thread(prompts.use_version, key, body.version, body.base_version)
    except prompts.PromptError as e:
        raise _fail(e) from e
    audit.record("prompt.use_version", user=actor, resource=key, decision="allow", version=body.version)
    return out


# ------------------------------------------------------------------ traces and evals

def _run_row(r, names: dict[str, str]) -> dict:
    v, report = r.verification or {}, r.report or {}
    scores = {}
    if r.report:
        scores = {"schema_valid": scorers.schema_valid(r.report), "no_pii": scorers.no_pii(r.report)}
    return {"id": r.id, "org": names.get(r.org_id, ""), "created_at": r.created_at, "status": r.status,
            "hypothesis": redactor.text(r.hypothesis) if r.share_content else None,
            "verdict": report.get("verdict"), "confidence": report.get("confidence"),
            "verified": v.get("verified"), "claims": v.get("total_claims"), "coverage": v.get("coverage"),
            "passed": v.get("passed"), "scores": scores, "model": r.model, "llm_mode": r.llm_mode,
            "requests": r.usage["requests"], "tokens": r.usage["input_tokens"] + r.usage["output_tokens"],
            "cost_usd_est": cost_usd(r), "elapsed_s": r.elapsed_s, "error": r.error, "trace_url": r.trace_url,
            "prompts": prompts_label(r.prompt_versions), "checkable": bool(r.report and r.synthetic)}


def _summary(rows: list[dict]) -> dict:
    done = [r for r in rows if r["status"] == "done"]
    checked = [r for r in done if r["coverage"] is not None]
    timed = [r["elapsed_s"] for r in done if r["elapsed_s"] is not None]
    return {"analyses": len(rows), "done": len(done), "failed": sum(r["status"] == "failed" for r in rows),
            "citation_coverage": round(sum(r["coverage"] for r in checked) / len(checked), 3) if checked else None,
            "verifier_pass_rate": round(sum(bool(r["passed"]) for r in checked) / len(checked), 3) if checked else None,
            "avg_seconds": round(sum(timed) / len(timed), 1) if timed else None,
            "cost_usd_est": round(sum(r["cost_usd_est"] or 0 for r in rows), 4)}


@router.get("/traces")
async def traces(org_id: str = "", limit: int = 100):
    def build():
        names = {o["id"]: o["name"] for o in orgs.list_all()}
        hide = evalsuite.eval_org_ids() if not org_id else set()      # eval runs have their own page section
        rows = [_run_row(r, names) for r in store.list(org_id=org_id or None) if r.org_id not in hide][:max(1, min(limit, 300))]
        return {"runs": rows, "summary": _summary(rows), "orgs": [{"id": k, "name": v} for k, v in names.items()],
                "langfuse": tracing.enabled(), "langfuse_host": settings.langfuse_host if tracing.enabled() else None}
    return await asyncio.to_thread(build)


@router.get("/traces/{run_id}/score")
async def trace_score(run_id: str):
    """Compare the sizing with the answer the demo data was built to give."""
    run = store.get(run_id)
    if not run or not run.report:
        raise HTTPException(404, "No finished report for this analysis.")
    return {"score": spike.score_run(run.report, run.queries) if run.synthetic else None}


# ------------------------------------------------------------------ evals

class EvalRun(BaseModel):
    ids: list[str] | None = None
    runs: int = Field(default=evalsuite.RUNS, ge=1, le=20)
    confirm_cost: bool = False


@router.get("/evals")
async def evals_board():
    def build():
        return {"evals": evalsuite.board(), "job": evalsuite.job(), "runs_per_eval": evalsuite.RUNS,
                "live": settings.llm_mode == "live" or bool(settings.eval_api_key), "model": settings.eval_model if settings.eval_api_key else settings.llm_model if settings.llm_mode == "live" else "scripted demo model",
                "langfuse": evalsuite.langfuse_links()}
    return await asyncio.to_thread(build)


@router.get("/evals/job")
async def evals_job():
    return evalsuite.job()


@router.post("/evals/run")
async def evals_run(body: EvalRun, actor: dict = Depends(staff)):
    ids = body.ids or [c["id"] for c in evalsuite.cases()]
    if unknown := [i for i in ids if not evalsuite.case(i)]:
        raise HTTPException(404, f"No such eval: {unknown[0]}")
    cost = evalsuite.cost_note(ids, body.runs)
    if cost["live"] and cost["model_calls"] and not body.confirm_cost:
        raise HTTPException(409, f"This makes about {cost['model_calls']:,} calls to the live model. Confirm to go on.")
    try:
        job = evalsuite.start(ids, body.runs)
    except RuntimeError as e:
        raise HTTPException(409, str(e)) from e
    audit.record("evals.run", user=actor, decision="info", evals=len(ids), runs=body.runs, model_calls=cost["model_calls"])
    return job


@router.get("/spike")
async def spike_last():
    return {**_spike_cache, "langfuse": tracing.enabled()}


@router.post("/spike")
async def spike_run(actor: dict = Depends(staff)):
    results = await spike.run_all()
    tracing.flush()
    _spike_cache.update(results=results, at=now_iso())
    audit.record("spike.run", user=actor, decision="info", failed=[r["id"] for r in results if r["status"] == "fail"])
    return _spike_cache
