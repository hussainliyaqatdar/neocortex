"""App state database: users, sessions, connectors, runs, audit log.

Kept separate from the analytics source database on purpose. Defaults to a local SQLite file.
Use Postgres (APP_DATABASE_URL) for any shared deployment, so state and the audit log survive redeploys."""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

from sqlalchemy import (Boolean, Column, DateTime, Integer, MetaData, String, Table, Text, create_engine, event, inspect, select, text)
from sqlalchemy.engine import Engine

from .config import ROOT, settings

meta = MetaData()


def _now() -> datetime:
    return datetime.now(timezone.utc)


users = Table(
    "users", meta,
    Column("id", String(32), primary_key=True),
    Column("email", String(255), unique=True, nullable=False),
    Column("name", String(120), nullable=False),
    Column("role", String(20), nullable=False),            # admin, steward, pm, reviewer
    Column("password_hash", String(300), nullable=True),   # null for SSO-only users
    Column("status", String(20), nullable=False, default="active"),
    Column("policy_json", Text, nullable=False, default="{}"),      # per-user policy override (see policy.py)
    Column("identities_json", Text, nullable=False, default="{}"),  # connector_id -> {db_role, email} mapping
    Column("created_at", DateTime(timezone=True), default=_now),
    Column("last_login_at", DateTime(timezone=True), nullable=True),
)

sessions = Table(
    "sessions", meta,
    Column("token_hash", String(64), primary_key=True),
    Column("user_id", String(32), nullable=False),
    Column("created_at", DateTime(timezone=True), default=_now),
    Column("expires_at", DateTime(timezone=True), nullable=False),
)

connectors = Table(
    "connectors", meta,
    Column("id", String(32), primary_key=True),
    Column("kind", String(40), nullable=False),
    Column("name", String(120), nullable=False),
    Column("config_json", Text, nullable=False, default="{}"),   # non-secret settings
    Column("secret_enc", Text, nullable=True),                   # Fernet token. Never returned by any API.
    Column("enabled", Boolean, nullable=False, default=True),
    Column("access_mode", String(20), nullable=False, default="manual"),  # manual, impersonate, mirror
    Column("cloud_approved", Boolean, nullable=False, default=False),
    Column("exposure_json", Text, nullable=False, default="{}"),  # table -> list of exposed columns. Default deny.
    Column("last_test_at", DateTime(timezone=True), nullable=True),
    Column("last_test_ok", Boolean, nullable=True),
    Column("last_test_detail", Text, nullable=True),
    Column("last_test_ms", Integer, nullable=True),
    Column("created_at", DateTime(timezone=True), default=_now),
    Column("created_by", String(255), nullable=True),
)

audit_log = Table(
    "audit_log", meta,
    Column("seq", Integer, primary_key=True, autoincrement=True),
    Column("ts", DateTime(timezone=True), nullable=False),
    Column("actor_type", String(10), nullable=False),     # user, agent, system
    Column("user_id", String(32), nullable=True),
    Column("user_email", String(255), nullable=True),
    Column("agent_id", String(60), nullable=True),
    Column("action", String(60), nullable=False),
    Column("resource", String(200), nullable=True),
    Column("decision", String(10), nullable=False),       # allow, deny, info
    Column("detail_json", Text, nullable=False, default="{}"),
    Column("prev_hash", String(64), nullable=False),
    Column("hash", String(64), nullable=False),
)

runs_table = Table(
    "runs", meta,
    Column("id", String(32), primary_key=True),
    Column("user_id", String(32), nullable=True),
    Column("created_at", String(40), nullable=False),
    Column("status", String(20), nullable=False),
    Column("hypothesis", Text, nullable=False),
    Column("data_json", Text, nullable=False),
)



# ---- Context layer (Phase 1.5): data dictionary and metric definitions, editable in the admin UI.
# New tables only, so existing app databases upgrade with create_all and no migration.
dict_tables = Table(
    "dict_tables", meta,
    Column("connector_id", String(32), primary_key=True),
    Column("schema_name", String(120), primary_key=True),
    Column("table_name", String(120), primary_key=True),
    Column("description", Text, nullable=False, default=""),
    Column("status", String(10), nullable=False, default="Draft"),      # Draft or Approved
    Column("updated_at", DateTime(timezone=True), default=_now),
    Column("updated_by", String(255), nullable=True),
)

dict_columns = Table(
    "dict_columns", meta,
    Column("connector_id", String(32), primary_key=True),
    Column("schema_name", String(120), primary_key=True),
    Column("table_name", String(120), primary_key=True),
    Column("column_name", String(120), primary_key=True),
    Column("description", Text, nullable=False, default=""),
    Column("pii", Boolean, nullable=False, default=False),
)

metric_areas = Table(
    "metric_areas", meta,
    Column("id", String(32), primary_key=True),
    Column("name", String(80), unique=True, nullable=False),
    Column("description", Text, nullable=False, default=""),
    Column("position", Integer, nullable=False, default=0),
    Column("created_at", DateTime(timezone=True), default=_now),
    Column("created_by", String(255), nullable=True),
)

metrics_table = Table(
    "metrics", meta,
    Column("id", String(32), primary_key=True),
    Column("area_id", String(32), nullable=False),
    Column("name", String(120), nullable=False),
    Column("definition", Text, nullable=False),
    Column("status", String(10), nullable=False, default="Draft"),      # Draft or Approved
    Column("owner", String(120), nullable=False, default=""),
    Column("grain", String(60), nullable=False, default=""),
    Column("caveat", Text, nullable=False, default=""),
    Column("updated_at", DateTime(timezone=True), default=_now),
    Column("updated_by", String(255), nullable=True),
)

app_settings = Table(
    "app_settings", meta,
    Column("key", String(80), primary_key=True),
    Column("value", Text, nullable=False, default=""),
)

# ---- Uploaded documents and the drafts made from them. The file itself and its text are not stored.
context_docs = Table(
    "context_docs", meta,
    Column("id", String(32), primary_key=True),
    Column("kind", String(12), nullable=False),                        # dictionary or metrics
    Column("connector_id", String(32), nullable=True),                 # dictionary uploads only
    Column("filename", String(200), nullable=False),
    Column("size", Integer, nullable=False),
    Column("note", Text, nullable=False, default=""),
    Column("uploaded_at", DateTime(timezone=True), default=_now),
    Column("uploaded_by", String(255), nullable=True),
    Column("table_ref", String(250), nullable=True),                    # dictionary uploads: ["schema", "table"]
)

# A draft waiting for a person to approve or reject it. Agents never read this table.
suggestions = Table(
    "suggestions", meta,
    Column("id", String(32), primary_key=True),
    Column("kind", String(8), nullable=False),                         # table or metric
    Column("doc_id", String(32), nullable=False),
    Column("connector_id", String(32), nullable=True),
    Column("key", String(400), nullable=False),                        # schema.table, or the metric name lowercased
    Column("payload_json", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), default=_now),
)


# ---- OAuth connections. Everything sensitive is Fernet-encrypted.
oauth_tokens = Table(
    "oauth_tokens", meta,
    Column("connector_id", String(32), primary_key=True),
    Column("data_enc", Text, nullable=False),                          # access and refresh token
    Column("binding", String(64), nullable=False),                     # endpoint, client and scope they were issued for
    Column("expires_at", DateTime(timezone=True), nullable=True),
    Column("needs_reconnect", Boolean, nullable=False, default=False),
    Column("connected_by", String(255), nullable=True),
    Column("connected_at", DateTime(timezone=True), default=_now),
)

oauth_pending = Table(
    "oauth_pending", meta,
    Column("state_hash", String(64), primary_key=True),
    Column("connector_id", String(32), nullable=False),
    Column("user_id", String(32), nullable=False),
    Column("session_hash", String(64), nullable=False),
    Column("data_enc", Text, nullable=False),                          # PKCE verifier and redirect URI
    Column("expires_at", DateTime(timezone=True), nullable=False),
)

oauth_clients = Table(
    "oauth_clients", meta,
    Column("connector_id", String(32), primary_key=True),
    Column("data_enc", Text, nullable=False),                          # client id registered with the vendor
)


@lru_cache(maxsize=1)
def engine() -> Engine:
    url = settings.app_database_url
    if url.startswith("sqlite"):
        Path(ROOT / "data").mkdir(parents=True, exist_ok=True)
        eng = create_engine(url, connect_args={"check_same_thread": False})

        @event.listens_for(eng, "connect")
        def _pragma(dbapi_conn, _):  # noqa: ANN001
            dbapi_conn.execute("PRAGMA journal_mode=WAL")
            dbapi_conn.execute("PRAGMA busy_timeout=5000")
    else:
        eng = create_engine(url, pool_pre_ping=True)
    return eng


def init() -> None:
    meta.create_all(engine())
    # create_all does not add columns to tables that already exist
    if "table_ref" not in {c["name"] for c in inspect(engine()).get_columns("context_docs")}:
        with engine().begin() as c:
            c.execute(text("ALTER TABLE context_docs ADD COLUMN table_ref VARCHAR(250)"))


def new_id() -> str:
    return uuid.uuid4().hex[:12]


def jloads(s: str | None, default=None):
    try:
        return json.loads(s) if s else (default if default is not None else {})
    except json.JSONDecodeError:
        return default if default is not None else {}


def row(r) -> dict | None:
    return dict(r._mapping) if r is not None else None


def get_one(table: Table, **where) -> dict | None:
    q = select(table)
    for k, v in where.items():
        q = q.where(table.c[k] == v)
    with engine().connect() as c:
        return row(c.execute(q.limit(1)).first())


def get_all(table: Table, order=None, **where) -> list[dict]:
    q = select(table)
    for k, v in where.items():
        q = q.where(table.c[k] == v)
    if order is not None:
        q = q.order_by(order)
    with engine().connect() as c:
        return [dict(r._mapping) for r in c.execute(q)]


def get_setting(key: str, default: str = "") -> str:
    r = get_one(app_settings, key=key)
    return r["value"] if r else default


def set_setting(key: str, value: str) -> None:
    from sqlalchemy import delete as sa_delete, insert
    with engine().begin() as c:
        c.execute(sa_delete(app_settings).where(app_settings.c.key == key))
        c.execute(insert(app_settings).values(key=key, value=value))
