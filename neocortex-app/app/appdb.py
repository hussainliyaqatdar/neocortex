"""App state database: organizations, users, sessions, connectors, runs, audit log.

Kept separate from the analytics source database on purpose. Defaults to a local SQLite file.
Use Postgres (APP_DATABASE_URL) for any shared deployment, so state and the audit log survive redeploys."""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

from sqlalchemy import (Boolean, Column, DateTime, Float, Integer, MetaData, String, Table, Text, UniqueConstraint, create_engine, event,
                        false, inspect, select, text)
from sqlalchemy.engine import Engine

from .config import ROOT, settings

meta = MetaData()


def _now() -> datetime:
    return datetime.now(timezone.utc)


organizations = Table(
    "organizations", meta,
    Column("id", String(32), primary_key=True),
    Column("name", String(80), unique=True, nullable=False),
    Column("created_at", DateTime(timezone=True), default=_now),
    Column("created_by", String(255), nullable=True),
)

# A person belongs to one organization. NeoCortex's own team (is_staff) belongs to none.
users = Table(
    "users", meta,
    Column("id", String(32), primary_key=True),
    Column("email", String(255), unique=True, nullable=False),
    Column("name", String(120), nullable=False),
    Column("role", String(20), nullable=False),            # admin, steward, pm, reviewer. "internal" for staff.
    Column("password_hash", String(300), nullable=True),   # null until the person sets one from their email link
    Column("status", String(20), nullable=False, default="active"),   # invited, active, disabled
    Column("policy_json", Text, nullable=False, default="{}"),      # per-user policy override (see policy.py)
    Column("identities_json", Text, nullable=False, default="{}"),  # connector_id -> {db_role, email} mapping
    Column("created_at", DateTime(timezone=True), default=_now),
    Column("last_login_at", DateTime(timezone=True), nullable=True),
    Column("org_id", String(32), nullable=True),
    Column("is_staff", Boolean, nullable=False, default=False, server_default=false()),
)

# One-time links emailed to set a password. Only the hash of the token is stored.
auth_tokens = Table(
    "auth_tokens", meta,
    Column("token_hash", String(64), primary_key=True),
    Column("user_id", String(32), nullable=False),
    Column("purpose", String(10), nullable=False),          # invite or reset
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("created_at", DateTime(timezone=True), default=_now),
)

# Edited agent prompts. With no active row for a key, the built-in text in prompts.py is used.
prompt_versions = Table(
    "prompt_versions", meta,
    Column("key", String(40), primary_key=True),
    Column("version", Integer, primary_key=True),
    Column("body", Text, nullable=False),
    Column("note", String(300), nullable=False, default=""),
    Column("active", Boolean, nullable=False, default=False),
    Column("created_at", DateTime(timezone=True), default=_now),
    Column("created_by", String(255), nullable=True),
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
    Column("org_id", String(32), nullable=True),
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
    Column("org_id", String(32), nullable=True),
)

runs_table = Table(
    "runs", meta,
    Column("id", String(32), primary_key=True),
    Column("user_id", String(32), nullable=True),
    Column("created_at", String(40), nullable=False),
    Column("status", String(20), nullable=False),
    Column("hypothesis", Text, nullable=False),
    Column("data_json", Text, nullable=False),
    Column("org_id", String(32), nullable=True),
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
    Column("name", String(80), nullable=False),
    Column("description", Text, nullable=False, default=""),
    Column("position", Integer, nullable=False, default=0),
    Column("created_at", DateTime(timezone=True), default=_now),
    Column("created_by", String(255), nullable=True),
    Column("org_id", String(32), nullable=True),
    UniqueConstraint("org_id", "name", name="uq_metric_areas_org_name"),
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
    Column("org_id", String(32), nullable=True),
    Column("sql", Text, nullable=True),                       # the formula that runs, when there is one
    Column("connector_id", String(32), nullable=True),        # the warehouse the formula runs on
)

# ---- Inferred semantic model (ontology). Meaning only: names, keys, joins, counts and category labels. No rows.
onto_tables = Table(
    "onto_tables", meta,
    Column("connector_id", String(32), primary_key=True),
    Column("schema_name", String(120), primary_key=True),
    Column("table_name", String(120), primary_key=True),
    Column("entity", String(120), nullable=False, default=""),
    Column("kind", String(12), nullable=False, default="entity"),        # entity, subtype, link, events
    Column("grain", Text, nullable=False, default=""),
    Column("description", Text, nullable=False, default=""),
    Column("primary_key", Text, nullable=False, default="[]"),
    Column("key_source", String(12), nullable=False, default=""),        # declared, inferred or none
    Column("row_count", Integer, nullable=True),
)

onto_columns = Table(
    "onto_columns", meta,
    Column("connector_id", String(32), primary_key=True),
    Column("schema_name", String(120), primary_key=True),
    Column("table_name", String(120), primary_key=True),
    Column("column_name", String(120), primary_key=True),
    Column("position", Integer, nullable=False, default=0),
    Column("data_type", String(60), nullable=False, default=""),
    Column("business_name", String(160), nullable=False, default=""),
    Column("description", Text, nullable=False, default=""),
    Column("semantic_type", String(20), nullable=False, default=""),
    Column("pii", Boolean, nullable=False, default=False),
    Column("null_pct", Integer, nullable=True),
    Column("distinct_count", Integer, nullable=True),
    Column("codes_json", Text, nullable=False, default="[]"),
)

onto_relationships = Table(
    "onto_relationships", meta,
    Column("id", String(32), primary_key=True),
    Column("connector_id", String(32), nullable=False),
    Column("from_schema", String(120), nullable=False),
    Column("from_table", String(120), nullable=False),
    Column("from_column", String(250), nullable=False),
    Column("to_schema", String(120), nullable=False),
    Column("to_table", String(120), nullable=False),
    Column("to_column", String(250), nullable=False),
    Column("cardinality", String(16), nullable=False, default=""),
    Column("match_pct", Integer, nullable=True),
    Column("evidence", Text, nullable=False, default=""),
    Column("confidence", String(8), nullable=False, default="Low"),
    Column("status", String(10), nullable=False, default="Draft"),       # Draft, Approved or Rejected
    Column("updated_by", String(255), nullable=True),
)

onto_events = Table(
    "onto_events", meta,
    Column("connector_id", String(32), primary_key=True),
    Column("name", String(160), primary_key=True),
    Column("source_table", String(250), nullable=False, default=""),
    Column("count", Integer, nullable=True),
    Column("first_seen", String(40), nullable=False, default=""),
    Column("last_seen", String(40), nullable=False, default=""),
    Column("properties_json", Text, nullable=False, default="[]"),
    Column("meaning", Text, nullable=False, default=""),
    Column("fired_on", String(40), nullable=False, default=""),
    Column("refs_json", Text, nullable=False, default="[]"),
    Column("state", String(12), nullable=False, default=""),             # both, data_only or code_only
    Column("status", String(10), nullable=False, default="Draft"),
    Column("updated_by", String(255), nullable=True),
)

onto_runs = Table(
    "onto_runs", meta,
    Column("id", String(32), primary_key=True),
    Column("connector_id", String(32), nullable=False),
    Column("status", String(10), nullable=False),                        # running, done or failed
    Column("message", Text, nullable=False, default=""),
    Column("started_at", DateTime(timezone=True), default=_now),
    Column("finished_at", DateTime(timezone=True), nullable=True),
    Column("summary_json", Text, nullable=False, default="{}"),
    Column("created_by", String(255), nullable=True),
)

# One row per run of one eval. The internal panel's pass rate is the share of the latest runs that passed.
eval_results = Table(
    "eval_results", meta,
    Column("id", String(32), primary_key=True),
    Column("batch_id", String(32), nullable=False),
    Column("case_id", String(60), nullable=False, index=True),
    Column("trial", Integer, nullable=False, default=1),
    Column("passed", Boolean, nullable=False, default=False),
    Column("checks_json", Text, nullable=False, default="{}"),     # {check: {ok, detail}}
    Column("llm_mode", String(10), nullable=False, default=""),
    Column("model", String(80), nullable=False, default=""),
    Column("prompts", String(300), nullable=False, default=""),
    Column("seconds", Float, nullable=True),
    Column("tokens", Integer, nullable=True),
    Column("analysis_id", String(32), nullable=True),
    Column("trace_url", Text, nullable=True),
    Column("error", Text, nullable=True),
    Column("created_at", DateTime(timezone=True), default=_now, index=True),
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
    Column("org_id", String(32), nullable=True),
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
    Column("org_id", String(32), nullable=True),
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


# Columns added after a table first shipped. create_all does not add them to tables that already exist.
_ADDED = {
    "users": (("org_id", "VARCHAR(32)"), ("is_staff", "BOOLEAN NOT NULL DEFAULT FALSE")),
    "connectors": (("org_id", "VARCHAR(32)"),),
    "audit_log": (("org_id", "VARCHAR(32)"),),
    "runs": (("org_id", "VARCHAR(32)"),),
    "metric_areas": (("org_id", "VARCHAR(32)"),),
    "metrics": (("org_id", "VARCHAR(32)"), ("sql", "TEXT"), ("connector_id", "VARCHAR(32)")),
    "context_docs": (("table_ref", "VARCHAR(250)"), ("org_id", "VARCHAR(32)")),
    "suggestions": (("org_id", "VARCHAR(32)"),),
}


def init() -> None:
    meta.create_all(engine())
    for table, columns in _ADDED.items():
        have = {c["name"] for c in inspect(engine()).get_columns(table)}
        for name, ddl in columns:
            if name not in have:
                with engine().begin() as c:
                    c.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))
    _area_names_per_org()


def _area_names_per_org() -> None:
    """Business area names were unique across the whole app. They are now unique within an organization."""
    old = [u for u in inspect(engine()).get_unique_constraints("metric_areas") if u["column_names"] == ["name"]]
    if not old:
        return
    if engine().dialect.name == "sqlite":            # SQLite cannot drop a constraint, so rebuild the table
        cols = ", ".join(col.name for col in metric_areas.columns)
        with engine().begin() as c:
            c.execute(text("DROP TABLE IF EXISTS metric_areas_new"))
            metric_areas.to_metadata(MetaData(), name="metric_areas_new").create(c)
            c.execute(text(f"INSERT INTO metric_areas_new ({cols}) SELECT {cols} FROM metric_areas"))
            c.execute(text("DROP TABLE metric_areas"))
            c.execute(text("ALTER TABLE metric_areas_new RENAME TO metric_areas"))
        return
    with engine().begin() as c:
        for u in old:
            c.execute(text(f'ALTER TABLE metric_areas DROP CONSTRAINT "{u["name"]}"'))
        c.execute(text("ALTER TABLE metric_areas ADD CONSTRAINT uq_metric_areas_org_name UNIQUE (org_id, name)"))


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
