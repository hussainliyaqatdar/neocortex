"""Source database access: seeding, schema reflection, and read-only query execution."""
from __future__ import annotations

import datetime as dt
import decimal
import time
from functools import lru_cache
from pathlib import Path

import hashlib

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.engine import Engine

from . import seed
from .config import settings


def _jsonable(v):
    if isinstance(v, (dt.datetime, dt.date)):
        return v.isoformat(sep=" ") if isinstance(v, dt.datetime) else v.isoformat()
    if isinstance(v, decimal.Decimal):
        return float(v)
    if isinstance(v, bytes):
        return "<bytes>"
    return v


@lru_cache(maxsize=1)
def write_engine() -> Engine:
    if settings.data_dialect == "sqlite":
        Path(seed.DATA_DIR).mkdir(parents=True, exist_ok=True)
    return create_engine(settings.data_database_url, pool_pre_ping=True)


@lru_cache(maxsize=1)
def read_engine() -> Engine:
    url = settings.data_database_url
    if settings.data_dialect == "sqlite":
        path = url.split("sqlite:///", 1)[1]
        eng = create_engine(f"sqlite:///file:{path}?mode=ro&uri=true")

        @event.listens_for(eng, "connect")
        def _register(dbapi_conn, _):  # noqa: ANN001 - masking helper used by gateway-rewritten queries
            dbapi_conn.create_function(
                "nc_hash", 1, lambda v: None if v is None else hashlib.sha256(str(v).encode()).hexdigest()[:16])
        return eng
    return create_engine(url, pool_pre_ping=True)


def ensure_seeded(force: bool = False) -> dict:
    eng = write_engine()
    needs = force
    if not needs:
        insp = inspect(eng)
        needs = "events" not in insp.get_table_names()
        if not needs:
            with eng.connect() as c:
                needs = c.execute(text("SELECT COUNT(*) FROM events")).scalar() == 0
    fixture = seed.DATA_DIR / "granola_fixture.json"
    truth = seed.DATA_DIR / "ground_truth.json"
    if needs or not fixture.exists() or not truth.exists():
        seed.run(eng)
        read_engine.cache_clear()
        return {"seeded": True}
    return {"seeded": False}


def reflect_schema() -> dict[str, list[dict]]:
    insp = inspect(write_engine())
    out: dict[str, list[dict]] = {}
    for t in sorted(insp.get_table_names()):
        out[t] = [{"name": c["name"], "type": str(c["type"])} for c in insp.get_columns(t)]
    return out


def table_counts() -> dict[str, int]:
    out = {}
    with write_engine().connect() as c:
        for t in reflect_schema():
            out[t] = int(c.execute(text(f'SELECT COUNT(*) FROM "{t}"')).scalar() or 0)
    return out


def run_readonly(guarded_sql: str, max_rows: int, timeout_s: int) -> dict:
    """Execute an already-validated, row-capped SELECT. Returns columns, rows, truncated, ms."""
    started = time.monotonic()
    eng = read_engine()
    with eng.connect() as conn:
        raw = None
        if settings.data_dialect == "postgres":
            conn.execute(text("SET TRANSACTION READ ONLY"))
            conn.execute(text(f"SET LOCAL statement_timeout = {int(timeout_s) * 1000}"))
        else:
            raw = conn.connection.driver_connection
            deadline = started + timeout_s
            raw.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10000)
        try:
            res = conn.execute(text(guarded_sql))
            cols = list(res.keys())
            rows = res.fetchall()
        finally:
            if raw is not None:
                raw.set_progress_handler(None, 0)
    truncated = len(rows) > max_rows
    rows = rows[:max_rows]
    return {
        "columns": cols,
        "rows": [[_jsonable(v) for v in r] for r in rows],
        "truncated": truncated,
        "ms": int((time.monotonic() - started) * 1000),
    }
