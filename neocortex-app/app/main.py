"""NeoCortex Phase 0 prototype: FastAPI app serving the API and the static UI."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import text

from . import db, fake_llm, granola, spike, tracing
from .config import settings
from .context import all_roles, dictionary, get_role
from .pipeline import execute_run
from .redact import redactor
from .runs import store

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("neocortex")
STATIC = Path(__file__).resolve().parent / "static"

COST_IN = float(os.getenv("COST_IN_PER_M", "1.5"))    # USD per million input tokens (standard-rate assumption)
COST_OUT = float(os.getenv("COST_OUT_PER_M", "7.5"))  # USD per million output tokens

EXAMPLES = [
    "Checkout drop-off is driven by shipping costs that appear too late in the flow.",
    "Coupon code confusion is a major reason customers abandon checkout.",
    "Mobile users abandon checkout more than desktop users because of the shipping step.",
]

_spike_cache: dict = {"results": None, "at": None}
_tasks: set[asyncio.Task] = set()


@asynccontextmanager
async def lifespan(app: FastAPI):
    info = await asyncio.to_thread(db.ensure_seeded)
    log.info("Demo data: %s", info)

    def names() -> set[str]:
        with db.write_engine().connect() as c:
            return {r[0] for r in c.execute(text("SELECT name FROM customers"))}

    redactor.set_known_names((await asyncio.to_thread(names)) | granola.known_names_from_fixture())
    tracing.setup()
    log.info("LLM mode: %s | Langfuse: %s | Granola: %s | DB: %s", settings.llm_mode,
             tracing.enabled(), settings.granola_mode, settings.data_dialect)
    yield
    tracing.flush()


app = FastAPI(title="NeoCortex Phase 0", lifespan=lifespan)
app.include_router(fake_llm.router)


# ------------------------------------------------------------------ access control

def _token() -> str:
    return hashlib.sha256((settings.access_code + "|neocortex-phase0").encode()).hexdigest()


def _authed(request: Request) -> bool:
    if not settings.access_code:
        return True
    return hmac.compare_digest(request.cookies.get("nc_session", ""), _token())


@app.middleware("http")
async def guard(request: Request, call_next):
    path = request.url.path
    if path.startswith("/fake-llm"):
        # Only the app itself may call the scripted model.
        if (request.client.host if request.client else "") not in ("127.0.0.1", "::1"):
            return JSONResponse({"detail": "Not found"}, status_code=404)
        return await call_next(request)
    if path.startswith("/api/") and path not in ("/api/health", "/api/login", "/api/auth") and not _authed(request):
        return JSONResponse({"detail": "Access code required"}, status_code=401)
    resp = await call_next(request)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["Cache-Control"] = "no-store" if path.startswith("/api/") else resp.headers.get("Cache-Control", "no-cache")
    return resp


def require_admin(request: Request) -> None:
    if not get_role(request.headers.get("x-nc-role", "pm")).can_admin:
        raise HTTPException(403, "Admin role required")


class Login(BaseModel):
    code: str


@app.post("/api/login")
async def login(body: Login, response: Response):
    if not settings.access_code:
        return {"ok": True}
    await asyncio.sleep(0.4)
    if not hmac.compare_digest(body.code, settings.access_code):
        raise HTTPException(401, "Wrong access code")
    response.set_cookie("nc_session", _token(), httponly=True, samesite="lax", secure=False, max_age=60 * 60 * 24 * 7)
    return {"ok": True}


@app.get("/api/auth")
async def auth(request: Request):
    return {"required": bool(settings.access_code), "authed": _authed(request)}


@app.get("/api/health")
async def health():
    return {"ok": True}


# ------------------------------------------------------------------ config and runs

@app.get("/api/config")
async def config():
    return {
        "llm_mode": settings.llm_mode, "model": settings.llm_model if settings.llm_mode == "live" else "Scripted demo model",
        "langfuse": tracing.enabled(), "langfuse_host": settings.langfuse_host if tracing.enabled() else None,
        "granola_mode": settings.granola_mode, "dialect": settings.data_dialect,
        "roles": all_roles(), "examples": EXAMPLES, "runs_today": store.runs_today(),
        "max_runs_per_day": settings.max_runs_per_day,
    }


class NewRun(BaseModel):
    hypothesis: str
    role: str = "pm"


def _public(run, include_events=True, after=0):
    d = run.to_dict(include_events=False)
    if include_events:
        d["events"] = run.events[after:]
        d["event_count"] = len(run.events)
    if run.status in ("queued", "running"):
        d["queries"] = {}
        d["report"] = None
    u = d["usage"]
    d["cost_usd_est"] = round((u["input_tokens"] * COST_IN + u["output_tokens"] * COST_OUT) / 1e6, 4) if run.llm_mode == "live" else None
    return d


@app.post("/api/runs")
async def create_run(body: NewRun):
    h = body.hypothesis.strip()
    if not 10 <= len(h) <= 1000:
        raise HTTPException(400, "Write a hypothesis between 10 and 1,000 characters.")
    if settings.llm_mode == "live" and store.runs_today() >= settings.max_runs_per_day:
        raise HTTPException(429, f"Daily limit of {settings.max_runs_per_day} live runs reached. Try again tomorrow.")
    run = store.create(h, get_role(body.role).key)
    run.llm_mode = settings.llm_mode
    task = asyncio.create_task(execute_run(run))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return {"id": run.id}


@app.get("/api/runs")
async def list_runs():
    return [{"id": r.id, "hypothesis": r.hypothesis, "role": r.role, "status": r.status, "created_at": r.created_at,
             "verdict": (r.report or {}).get("verdict"), "llm_mode": r.llm_mode} for r in store.list()[:50]]


@app.get("/api/runs/{run_id}")
async def get_run(run_id: str, after: int = 0):
    run = store.get(run_id)
    if not run:
        raise HTTPException(404, "Run not found")
    return _public(run, after=after)


@app.get("/api/runs/{run_id}/score")
async def score(run_id: str):
    run = store.get(run_id)
    if not run or not run.report:
        raise HTTPException(404, "No finished report for this run")
    return {"score": spike.score_run(run.report, run.queries)}


# ------------------------------------------------------------------ admin (simulated role, Phase 0)

@app.get("/api/admin/overview", dependencies=[Depends(require_admin)])
async def overview():
    d = dictionary()
    counts = await asyncio.to_thread(db.table_counts)
    connectors = [
        {"name": "NovaCart warehouse", "type": f"SQL ({settings.data_dialect})", "category": "Transactions and clickstream",
         "status": "connected", "detail": "Synthetic demo data, read-only connection", "tables": counts},
        {"name": "Granola", "type": "REST API", "category": "Sales and CS calls", "status": "connected" if settings.granola_mode == "live" else "fixture",
         "detail": ("Live API with Bearer key" if settings.granola_mode == "live" else "Granola-shaped fixtures. Set GRANOLA_API_KEY for the live API."), "tables": {}},
    ]
    planned = ["Snowflake", "Databricks", "AWS Athena", "AWS Redshift", "Mixpanel", "Amplitude", "Hotjar", "Zendesk", "Freshdesk"]
    return {
        "connectors": connectors, "planned_connectors": planned,
        "dictionary": {t: {"description": v["description"], "status": v["status"],
                           "columns": [{"name": c, "description": cv["description"], "pii": bool(cv.get("pii"))}
                                       for c, cv in v["columns"].items()]} for t, v in d["tables"].items()},
        "metrics": d["metrics"], "roles": all_roles(),
        "runs": {"total": len(store.list())},
    }


@app.get("/api/admin/spike", dependencies=[Depends(require_admin)])
async def spike_last():
    return _spike_cache


@app.post("/api/admin/spike", dependencies=[Depends(require_admin)])
async def spike_run():
    from .runs import now_iso
    results = await spike.run_all()
    tracing.flush()
    _spike_cache.update(results=results, at=now_iso())
    return _spike_cache


# ------------------------------------------------------------------ static UI

@app.get("/")
async def index():
    return FileResponse(STATIC / "index.html")


@app.get("/admin")
async def admin_page():
    return FileResponse(STATIC / "admin.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")
