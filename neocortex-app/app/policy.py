"""Roles, per-user policy, and the effective policy the gateway enforces (FR-R2 to FR-R5, FR-R9, FR-R11).

Table and column access is not managed per user here. It is decided by the database privileges behind the
credentials set under Connectors (and, in mirror or impersonate mode, by the person's mapped database role).
Per user, NeoCortex limits only actions and sources. Roles still hide customer names and emails by default.

Effective policy = role defaults, overridden per key by the user's own policy, then narrowed by
  1. what the connector exposes to agents (default deny, FR-C3), and
  2. what the source itself allows the user's mapped database role to read (mirror or impersonate mode).
Narrowing only ever removes access. The source can deny what NeoCortex allows, never the reverse."""
from __future__ import annotations

import copy
import logging
from dataclasses import dataclass, field

from . import appdb, connectors

log = logging.getLogger(__name__)

PERMISSIONS = {
    "run_analysis": "Run analyses",
    "view_reports": "View reports",
    "export": "Export reports",
    "edit_dictionary": "Edit data dictionary",
    "approve_metrics": "Approve metrics",
    "view_audit": "Export and verify the full audit log (API)",
    "manage_users": "Manage users and policy",
    "manage_connectors": "Manage connectors",
}
_ALL = set(PERMISSIONS)
# Source keys are connector categories. "sql" and "calls" existed first.
SOURCES = ("sql", "calls", "clickstream", "support", "recordings")
SOURCE_NAMES = {"clickstream": "Product analytics", "support": "Support tickets (Zendesk)",
                "recordings": "Survey feedback"}
ALL_SOURCES = {s: True for s in SOURCES}

ROLES: dict[str, dict] = {
    "admin": {
        "label": "Admin", "description": "Manages users, connectors, policy and the audit log. Sees every field.",
        "permissions": _ALL, "can_admin": True,
        "policy": {"actions": {"run": True, "view": True, "export": True}, "sources": dict(ALL_SOURCES),
                   "fields": {}},
    },
    "steward": {
        "label": "Steward", "description": "Owns the dictionary and metrics. Runs analyses. No user or connector admin.",
        "permissions": {"run_analysis", "view_reports", "export", "edit_dictionary", "approve_metrics"}, "can_admin": False,
        "policy": {"actions": {"run": True, "view": True, "export": True}, "sources": dict(ALL_SOURCES),
                   "fields": {"customers.email": "deny", "customers.name": "deny"}},
    },
    "pm": {
        "label": "PM", "description": "Runs analyses and exports reports. Personal data columns are hidden.",
        "permissions": {"run_analysis", "view_reports", "export"}, "can_admin": False,
        "policy": {"actions": {"run": True, "view": True, "export": True}, "sources": dict(ALL_SOURCES),
                   "fields": {"customers.email": "deny", "customers.name": "deny"}},
    },
    "reviewer": {
        "label": "Reviewer", "description": "Reads reports and evidence. Cannot start analyses or export.",
        "permissions": {"view_reports"}, "can_admin": False,
        "policy": {"actions": {"run": False, "view": True, "export": False}, "sources": dict(ALL_SOURCES),
                   "fields": {"customers.email": "deny", "customers.name": "deny"}},
    },
}


@dataclass
class EffectivePolicy:
    user_id: str
    email: str
    name: str
    key: str                      # role key
    label: str
    description: str
    can_admin: bool
    permissions: frozenset
    actions: dict
    tables: frozenset
    denied_columns: dict          # table -> frozenset(columns)
    masked_columns: dict          # table -> {column: "hash" | "mask"}
    sql_allowed: bool
    calls_allowed: bool
    sql_connector_id: str | None = None
    calls_connector_id: str | None = None
    db_role: str | None = None
    notes: list[str] = field(default_factory=list)   # why something is unavailable, shown in reports
    schema_of: dict = field(default_factory=dict)    # plain table name -> the schema it is read from
    home_schema: str = ""                            # tables here are addressed by plain name, others are qualified
    app_sources: dict = field(default_factory=dict)  # category -> connector id, for OAuth sources this user may use


def validate_policy(p: dict) -> dict:
    """Clean a user-supplied policy override. Unknown keys are dropped, bad values raise ValueError."""
    out: dict = {}
    for k in ("actions", "sources"):
        if k in p:
            if not isinstance(p[k], dict):
                raise ValueError(f"{k} must be an object")
            allowed = {"actions": ("run", "view", "export"), "sources": SOURCES}[k]
            out[k] = {a: bool(v) for a, v in p[k].items() if a in allowed}
    return out


def merged(role: str, override: dict) -> dict:
    base = copy.deepcopy(ROLES.get(role, ROLES["pm"])["policy"])
    for k in ("actions", "sources"):     # anything else in an old stored policy is ignored
        base.setdefault(k, {}).update((override or {}).get(k, {}))
    return base


def _reachable_schema(sql_rec: dict, notes: list[str]) -> dict | None:
    """The warehouse's tables, or None with a note when it cannot be reached. A database that is down
    removes that source for everyone. It must not stop the page from loading at all."""
    try:
        return connectors.schema_of(sql_rec)
    except Exception as e:  # noqa: BLE001 - fail closed, and keep the rest of the person's access
        log.warning("Warehouse %s could not be reached: %s", sql_rec.get("name"), str(e)[:200])
        notes.append("Warehouse unavailable: NeoCortex could not reach it. Ask an admin to check the connection.")
        return None


def _warehouse(warehouse_id: str | None) -> dict | None:
    """The warehouse a person picked, if it is one of this organization's databases. Otherwise the default one."""
    if warehouse_id:
        rec = connectors.get(warehouse_id)
        cls = connectors.REGISTRY.get(rec["kind"]) if rec else None
        if rec and cls and cls.category == "sql":
            return rec
    return connectors.primary("sql", only_usable=False)


def effective(user: dict, warehouse_id: str | None = None) -> EffectivePolicy:
    role = user["role"] if user["role"] in ROLES else "pm"
    meta = ROLES[role]
    pol = merged(role, appdb.jloads(user.get("policy_json")))
    notes: list[str] = []
    run_ok = bool(pol["actions"].get("run"))

    # ---- SQL source
    tables: set[str] = set()
    denied: dict[str, set[str]] = {}
    masked: dict[str, dict[str, str]] = {}
    sql_id, db_role = None, None
    schema_of: dict[str, str] = {}
    home = ""
    sql_rec = _warehouse(warehouse_id)
    if sql_rec:
        ok, why = connectors.usable(sql_rec)
        if not ok:
            notes.append(f"Warehouse unavailable: connector is {why}.")
        elif pol["sources"].get("sql") and (schema := _reachable_schema(sql_rec, notes)) is not None:
            sql_id = sql_rec["id"]
            home = connectors.home_schema(sql_rec)
            ts_map = appdb.jloads(sql_rec["config_json"]).get("table_schemas") or {}
            exposure = connectors.exposure_of(sql_rec)
            for t, cols in exposure.items():
                if t in schema:
                    tables.add(t)
                    exposed = set(cols)
                    hidden = {c["name"] for c in schema[t]} - exposed
                    if hidden:
                        denied[t] = set(hidden)
            for key, mode in pol["fields"].items():
                t, c = key.split(".", 1)
                if t not in tables:
                    continue
                if mode == "deny":
                    denied.setdefault(t, set()).add(c)
                elif mode in ("hash", "mask"):
                    masked.setdefault(t, {})[c] = mode
            # ---- source-side narrowing (FR-R9, FR-R11)
            if sql_rec["access_mode"] in ("mirror", "impersonate"):
                ident = appdb.jloads(user.get("identities_json")).get(sql_rec["id"], {})
                db_role = ident.get("db_role")
                if not db_role:
                    tables, sql_id = set(), None
                    notes.append("Your account is not mapped to a database role, so the warehouse is unavailable. Ask an admin.")
                else:
                    try:
                        src = connectors.instance(sql_rec).source_policy(db_role)
                    except Exception as e:  # noqa: BLE001 - fail closed
                        src, tables, sql_id = None, set(), None
                        notes.append(f"Could not read source-side access for role '{db_role}': {str(e)[:100]}")
                    if src:
                        tables &= src["tables"]
                        for t, cols in src["denied_columns"].items():
                            if t in tables:
                                denied.setdefault(t, set()).update(cols)
            if not tables and sql_id:
                notes.append("No tables are exposed to you.")
    sql_allowed = bool(run_ok and sql_id and tables)
    if sql_id:
        schema_of = {t: ts_map.get(t, home) for t in tables}

    # ---- calls source
    calls_rec = connectors.primary("calls", only_usable=False)
    calls_id = None
    if calls_rec and pol["sources"].get("calls"):
        ok, why = connectors.usable(calls_rec)
        if ok:
            calls_id = calls_rec["id"]
        else:
            notes.append(f"Call notes unavailable: connector is {why}.")
    calls_allowed = bool(run_ok and calls_id)

    # ---- OAuth sources: product analytics, support tickets, survey feedback
    app_sources: dict[str, str] = {}
    for category, label in SOURCE_NAMES.items():
        rec = connectors.primary(category, only_usable=False)
        if not rec or not pol["sources"].get(category):
            continue
        ok, why = connectors.usable(rec)
        if not ok:
            notes.append(f"{label} unavailable: connector is {why}.")
        elif run_ok:
            app_sources[category] = rec["id"]

    return EffectivePolicy(
        user_id=user["id"], email=user["email"], name=user["name"], key=role, label=meta["label"],
        description=meta["description"], can_admin=meta["can_admin"], permissions=frozenset(meta["permissions"]),
        actions=pol["actions"], tables=frozenset(tables), denied_columns={t: frozenset(c) for t, c in denied.items()},
        masked_columns=masked, sql_allowed=sql_allowed, calls_allowed=calls_allowed,
        sql_connector_id=sql_id, calls_connector_id=calls_id, db_role=db_role, notes=notes,
        schema_of=schema_of, home_schema=home, app_sources=app_sources)


def preview_tree(ep: EffectivePolicy) -> dict:
    """What this user's agent can reach. Used by the admin 'View as user' page (FR-R7)."""
    sql_rec = connectors.get(ep.sql_connector_id) if ep.sql_connector_id else None
    tree = {"role": ep.key, "actions": ep.actions, "notes": ep.notes, "db_role": ep.db_role,
            "sources": {"sql": ep.sql_allowed, "calls": ep.calls_allowed,
                        **{c: c in ep.app_sources for c in SOURCE_NAMES}}, "tables": []}
    if sql_rec:
        schema = connectors.schema_of(sql_rec)
        for t in sorted(ep.tables):
            den = ep.denied_columns.get(t, frozenset())
            msk = ep.masked_columns.get(t, {})
            tree["tables"].append({"table": t, "schema": ep.schema_of.get(t, ep.home_schema), "columns": [
                {"name": c["name"], "access": "deny" if c["name"] in den else msk.get(c["name"], "show")}
                for c in schema.get(t, [])]})
    return tree


def matrix() -> list[dict]:
    return [{"key": k, "label": v["label"], "description": v["description"],
             "permissions": {p: (p in v["permissions"]) for p in PERMISSIONS}, "policy": v.get("policy", {})}
            for k, v in ROLES.items()]
