"""Connector registry and manager. Secrets are encrypted at rest and never leave this module in plain form
except to the adapter that needs them (FR-C2)."""
from __future__ import annotations

import json
import re
import logging
import time
from datetime import datetime, timezone

from sqlalchemy import delete as sa_delete, insert, update

from .. import appdb, oauth, security, tenancy
from ..config import settings
from .acme_demo import AcmeDemo
from .base import Connector, ConnectorError, PlannedConnector
from .demo_warehouse import DemoWarehouse
from .freshbite_demo import FreshBiteDemo
from .wwi_sample import WwiSample
from .github import GitHubRepo
from .granola import Granola
from .hotjar import Hotjar
from .mcp import Amplitude, Mixpanel
from .postgres import Postgres
from .snowflake import Snowflake
from .zendesk import Zendesk

REGISTRY: dict[str, type[Connector]] = {c.kind: c for c in (
    DemoWarehouse, Postgres, Snowflake, Mixpanel, Amplitude, Zendesk, Hotjar, Granola, AcmeDemo, FreshBiteDemo, GitHubRepo,
    WwiSample)}

log = logging.getLogger("neocortex.connectors")

PLANNED = [
    PlannedConnector("redshift", "AWS Redshift", "sql", 2, "Wave 2."),
    PlannedConnector("freshdesk", "Freshdesk", "support", 2, "Wave 2."),
    PlannedConnector("databricks", "Databricks", "sql", 3, "Wave 3."),
    PlannedConnector("athena", "AWS Athena", "sql", 3, "Wave 3."),
]

CATEGORIES = {"sql": "Databases and warehouses", "clickstream": "Clickstream events", "support": "Customer support",
              "calls": "Sales and CS calls", "recordings": "Surveys and feedback",
              "code": "Code repositories (to explain product events)"}


def catalog() -> list[dict]:
    hidden = OLD_DEMO_WAREHOUSES if settings.wwi_database_url else ()      # the sample replaces them
    return [c.meta() for c in REGISTRY.values() if not c.builtin and c.kind not in hidden] + [p.meta() for p in PLANNED]


def _split(kind: str, values: dict) -> tuple[dict, dict]:
    cls = REGISTRY[kind]
    known = {f.name: f for f in cls.fields}
    extra = set(values) - set(known)
    if extra:
        raise ConnectorError(f"Unknown field(s): {', '.join(sorted(extra))}")
    cfg, sec = {}, {}
    for name, f in known.items():
        if name not in values:
            continue
        v = values[name]
        if f.secret:
            if v not in (None, ""):
                sec[name] = str(v)
        else:
            cfg[name] = int(v) if f.type == "number" and str(v).strip() != "" else v
    return cfg, sec


def _validate_required(kind: str, cfg: dict, sec: dict) -> None:
    for f in REGISTRY[kind].fields:
        have = sec.get(f.name) if f.secret else cfg.get(f.name)
        if f.required and have in (None, ""):
            raise ConnectorError(f"{f.label} is required.")
        if f.type == "select" and not f.secret and cfg.get(f.name) not in (None, "") and cfg[f.name] not in f.options:
            raise ConnectorError(f"{f.label} must be one of: {', '.join(f.options)}.")


def _check_mode(kind: str, mode: str) -> str:
    caps = REGISTRY[kind].capabilities
    if mode not in ("manual", "mirror", "impersonate"):
        raise ConnectorError("Access mode must be manual, mirror or impersonate.")
    if mode == "mirror" and not caps["rbac_introspection"]:
        raise ConnectorError("This connector cannot read source-side access, so mirror mode is not available.")
    if mode == "impersonate" and not caps["impersonation"]:
        raise ConnectorError("This connector cannot impersonate users, so impersonate mode is not available.")
    return mode


# ---------------------------------------------------------------- read
def public(rec: dict) -> dict:
    """Safe to send to a browser. No secret values, only whether each is set."""
    cls = REGISTRY.get(rec["kind"])
    sec = json.loads(security.decrypt(rec.get("secret_enc")) or "{}")
    exp = exposure_of(rec)
    return {
        "id": rec["id"], "kind": rec["kind"], "name": rec["name"], "category": cls.category if cls else "?",
        "label": cls.label if cls else rec["kind"], "backing": cls.backing if cls else "",
        "enabled": bool(rec["enabled"]), "access_mode": rec["access_mode"], "cloud_approved": bool(rec["cloud_approved"]),
        "synthetic": is_synthetic(rec), "builtin": bool(cls and cls.builtin),
        "config": appdb.jloads(rec["config_json"]), "secrets_set": {k: True for k in sec},
        "fields": [f.public() for f in cls.fields] if cls else [],
        "capabilities": cls.capabilities if cls else {},
        "exposure": exp, "exposed_tables": len(exp), "exposed_columns": sum(len(v) for v in exp.values()),
        "last_test_at": rec["last_test_at"].isoformat() if rec.get("last_test_at") else None,
        "last_test_ok": rec.get("last_test_ok"), "last_test_detail": rec.get("last_test_detail"),
        "last_test_ms": rec.get("last_test_ms"), "created_by": rec.get("created_by"),
        "primary": is_primary(rec), "table_schemas": appdb.jloads(rec["config_json"]).get("table_schemas") or {},
        "auth": cls.auth if cls else "", **(_auth_view(rec) if cls and cls.auth else {}),
    }


def _auth_view(rec: dict) -> dict:
    inst = instance(rec)
    return {"oauth": inst.status(), "setup_help": inst.setup_help()}


def dialect_of(rec: dict) -> str:
    return instance(rec).dialect


def list_all() -> list[dict]:
    """The connectors of the organization in scope. None in scope means none."""
    org = tenancy.current()
    return appdb.get_all(appdb.connectors, order=appdb.connectors.c.created_at, org_id=org) if org else []


def get(cid: str) -> dict | None:
    """None for another organization's connector, exactly as for one that does not exist."""
    rec = appdb.get_one(appdb.connectors, id=cid)
    return rec if rec and tenancy.current() and rec["org_id"] == tenancy.current() else None


def _primary_key(category: str) -> str:
    return f"primary_{category}:{tenancy.current()}"


def instance(rec: dict) -> Connector:
    cls = REGISTRY[rec["kind"]]
    sec = json.loads(security.decrypt(rec.get("secret_enc")) or "{}")
    return cls(rec, appdb.jloads(rec["config_json"]), sec)


def is_synthetic(rec: dict) -> bool:
    """Synthetic data may be used with a cloud model without approval (FR-S8)."""
    if rec["kind"] == "demo_warehouse":
        return settings.data_database_url.startswith("sqlite")
    if rec["kind"] in ("acme_demo", "freshbite_demo", "wwi_sample"):
        return True
    if rec["kind"] == "granola":
        return not json.loads(security.decrypt(rec.get("secret_enc")) or "{}").get("api_key")
    return False


def cloud_ok(rec: dict | None) -> bool:
    """May this connector's content be sent to a cloud service (model or trace backend)? Synthetic data always may."""
    return rec is None or is_synthetic(rec) or bool(rec["cloud_approved"])


def usable(rec: dict) -> tuple[bool, str]:
    if not rec["enabled"]:
        return False, "disabled"
    cls = REGISTRY.get(rec["kind"])
    if cls and cls.auth and not instance(rec).status()["connected"]:
        return False, "not connected"
    if settings.llm_mode == "live" and not is_synthetic(rec) and not rec["cloud_approved"]:
        return False, "not approved for the cloud model"
    return True, ""


def primary(category: str, *, only_usable: bool = True) -> dict | None:
    """The connector agents use for a category. The admin's choice ("Use for analysis") comes first, then the
    others in creation order. Returns the first usable one. With only_usable=False and nothing usable, falls
    back to an enabled one, then any, so the caller can explain why it cannot be used."""
    cands = [r for r in list_all() if REGISTRY.get(r["kind"]) and REGISTRY[r["kind"]].category == category]
    pref = appdb.get_setting(_primary_key(category))
    cands.sort(key=lambda r: r["id"] != pref)       # stable: the preferred one first, creation order otherwise
    for rec in cands:
        if usable(rec)[0]:
            return rec
    if only_usable:
        return None
    return next((r for r in cands if r["enabled"]), cands[0] if cands else None)


def set_primary(cid: str) -> dict:
    rec = get(cid)
    if not rec or not REGISTRY.get(rec["kind"]):
        raise ConnectorError("Connector not found.")
    cat = REGISTRY[rec["kind"]].category
    appdb.set_setting(_primary_key(cat), cid)
    return rec


def is_primary(rec: dict) -> bool:
    cat = REGISTRY[rec["kind"]].category if REGISTRY.get(rec["kind"]) else ""
    p = primary(cat, only_usable=False) if cat else None
    return bool(p and p["id"] == rec["id"])


# ---------------------------------------------------------------- write
def create(kind: str, name: str, values: dict, access_mode: str, user: dict | None) -> dict:
    if kind not in REGISTRY or REGISTRY[kind].builtin:
        raise ConnectorError("Unknown connector type.")
    name = (name or "").strip()
    if not 2 <= len(name) <= 80:
        raise ConnectorError("Give the connector a name of 2 to 80 characters.")
    cfg, sec = _split(kind, values)
    cfg = REGISTRY[kind].clean(cfg)
    _validate_required(kind, cfg, sec)
    cid = appdb.new_id()
    org = tenancy.require()
    with appdb.engine().begin() as c:
        c.execute(insert(appdb.connectors).values(
            id=cid, org_id=org, kind=kind, name=name, config_json=json.dumps(cfg), enabled=True,
            secret_enc=security.encrypt(json.dumps(sec)) if sec else None,
            access_mode=_check_mode(kind, access_mode or "manual"), cloud_approved=False, exposure_json="{}",
            created_at=datetime.now(timezone.utc), created_by=(user or {}).get("email")))
    if REGISTRY[kind].share_all_on_create:
        schema = instance(get(cid)).schema()
        set_exposure(cid, {t: [c["name"] for c in cols] for t, cols in schema.items()})
    return get(cid)


def edit(cid: str, *, name: str | None = None, values: dict | None = None, access_mode: str | None = None,
         clear_secrets: list[str] | None = None) -> dict:
    rec = get(cid)
    if not rec:
        raise ConnectorError("Connector not found.")
    cfg = appdb.jloads(rec["config_json"])
    sec = json.loads(security.decrypt(rec.get("secret_enc")) or "{}")
    if values:
        ncfg, nsec = _split(rec["kind"], values)
        cfg.update(ncfg)
        sec.update(nsec)               # rotate: only secrets that were sent are replaced
    for k in clear_secrets or []:
        sec.pop(k, None)               # revoke
    if not REGISTRY[rec["kind"]].builtin:
        cfg = REGISTRY[rec["kind"]].clean(cfg)
        _validate_required(rec["kind"], cfg, sec)
    vals: dict = {"config_json": json.dumps(cfg), "secret_enc": security.encrypt(json.dumps(sec)) if sec else None}
    if name is not None:
        if not 2 <= len(name.strip()) <= 80:
            raise ConnectorError("Give the connector a name of 2 to 80 characters.")
        vals["name"] = name.strip()
    if access_mode is not None:
        vals["access_mode"] = _check_mode(rec["kind"], access_mode)
    with appdb.engine().begin() as c:
        c.execute(update(appdb.connectors).where(appdb.connectors.c.id == cid).values(**vals))
    if REGISTRY[rec["kind"]].auth:
        oauth.forget_if_stale(instance(get(cid)))     # a token never follows a changed account or client
        forget_cached(cid)
    return get(cid)


def forget_cached(cid: str) -> None:
    _schema_cache.pop(cid, None)
    _catalog_cache.pop(cid, None)


def set_enabled(cid: str, enabled: bool) -> dict:
    with appdb.engine().begin() as c:
        c.execute(update(appdb.connectors).where(appdb.connectors.c.id == cid).values(enabled=bool(enabled)))
    return get(cid)


def set_cloud_approval(cid: str, approved: bool) -> dict:
    with appdb.engine().begin() as c:
        c.execute(update(appdb.connectors).where(appdb.connectors.c.id == cid).values(cloud_approved=bool(approved)))
    return get(cid)


def delete(cid: str) -> None:
    rec = get(cid)
    if rec and REGISTRY.get(rec["kind"]) and REGISTRY[rec["kind"]].auth:
        oauth.disconnect(instance(rec))
        oauth.forget(cid)
    forget_cached(cid)
    with appdb.engine().begin() as c:
        c.execute(sa_delete(appdb.connectors).where(appdb.connectors.c.id == cid))


def run_test(cid: str) -> dict:
    rec = get(cid)
    if not rec:
        raise ConnectorError("Connector not found.")
    t = time.monotonic()
    try:
        res = instance(rec).test()
    except Exception as e:  # noqa: BLE001
        res = {"ok": False, "detail": (str(e).splitlines() or [type(e).__name__])[0][:220], "warnings": [],
               "ms": int((time.monotonic() - t) * 1000)}
    with appdb.engine().begin() as c:
        c.execute(update(appdb.connectors).where(appdb.connectors.c.id == cid).values(
            last_test_at=datetime.now(timezone.utc), last_test_ok=res["ok"], last_test_detail=res["detail"],
            last_test_ms=res.get("ms")))
    return res


# ---------------------------------------------------------------- schema and exposure (FR-C3, FR-C4)
_schema_cache: dict[str, tuple[float, dict]] = {}


def schema_of(rec: dict, refresh: bool = False) -> dict[str, list[dict]]:
    hit = _schema_cache.get(rec["id"])
    if hit and not refresh and time.time() - hit[0] < 60:
        return hit[1]
    s = instance(rec).schema()
    _schema_cache[rec["id"]] = (time.time(), s)
    return s


def set_exposure(cid: str, exposure: dict[str, list[str]]) -> dict:
    rec = get(cid)
    if not rec:
        raise ConnectorError("Connector not found.")
    sch = schema_of(rec, refresh=True)
    clean: dict[str, list[str]] = {}
    for t, cols in exposure.items():
        if t not in sch:
            raise ConnectorError(f"Unknown table: {t}")
        valid = {c["name"] for c in sch[t]}
        bad = [c for c in cols if c not in valid]
        if bad:
            raise ConnectorError(f"Unknown column(s) in {t}: {', '.join(bad)}")
        if cols:
            clean[t] = list(cols)
    with appdb.engine().begin() as c:
        c.execute(update(appdb.connectors).where(appdb.connectors.c.id == cid).values(exposure_json=json.dumps(clean)))
    return get(cid)


# ---------------------------------------------------------------- catalog and scope (schemas x tables)
_catalog_cache: dict[str, tuple[float, dict]] = {}


def home_schema(rec: dict) -> str:
    return instance(rec).home_schema()


def catalog_of(rec: dict, refresh: bool = False) -> dict[str, dict[str, list[dict]]]:
    """Everything the connection can see: {schema: {table: [{name, type}]}}. Cached for a minute."""
    hit = _catalog_cache.get(rec["id"])
    if hit and not refresh and time.time() - hit[0] < 60:
        return hit[1]
    cat = instance(rec).catalog()
    _catalog_cache[rec["id"]] = (time.time(), cat)
    return cat


def selection_of(rec: dict) -> list[dict]:
    """What a person ticked, as a list of {schema, table, columns}. Plain name -> schema comes from the config."""
    home = home_schema(rec)
    ts = appdb.jloads(rec["config_json"]).get("table_schemas") or {}
    return [{"schema": ts.get(t, home), "table": t, "columns": cols}
            for t, cols in appdb.jloads(rec["exposure_json"]).items()]


def scope_of(rec: dict) -> list[dict]:
    """What agents may use: the ticked tables, less any that an exclusion pattern matches."""
    patterns = exclude_patterns(rec)
    return [s for s in selection_of(rec) if not excluded_by(patterns, s["schema"], s["table"])]


def exposure_of(rec: dict) -> dict[str, list[str]]:
    """{table: columns} in scope. Use this, not the stored ticks, wherever access is decided."""
    return {s["table"]: s["columns"] for s in scope_of(rec)}


# ---------------------------------------------------------------- exclusion patterns
MAX_PATTERNS, MAX_PATTERN_LEN = 20, 100
_REPEATED_GROUP = re.compile(r"\([^()]*[*+{][^()]*\)\s*[*+{]")      # (a+)+ can take forever to not match


def exclude_patterns(rec: dict) -> list[str]:
    return appdb.jloads(rec["config_json"]).get("exclude_tables") or []


def clean_patterns(patterns: list[str]) -> list[str]:
    out = list(dict.fromkeys(p.strip() for p in patterns or [] if p and p.strip()))
    if len(out) > MAX_PATTERNS:
        raise ConnectorError(f"Use at most {MAX_PATTERNS} exclusion patterns.")
    for p in out:
        if len(p) > MAX_PATTERN_LEN:
            raise ConnectorError(f"An exclusion pattern can be up to {MAX_PATTERN_LEN} characters.")
        if _REPEATED_GROUP.search(p):
            raise ConnectorError(f"'{p}' repeats a group that already repeats, which can stall matching. Simplify it.")
        try:
            re.compile(p)
        except re.error as e:
            raise ConnectorError(f"'{p}' is not a valid regular expression: {e}.") from e
    return out


def excluded_by(patterns: list[str], schema: str, table: str) -> str:
    """The first pattern that matches the table name or schema.table (ignoring case), or "" when none does."""
    for p in patterns:
        if re.search(p, table, re.I) or re.search(p, f"{schema}.{table}", re.I):
            return p
    return ""


def set_scope(cid: str, selection: list[dict], exclude: list[str] | None = None) -> dict:
    """Choose which schema x table combinations (and columns) agents may use. Default deny: anything not listed
    is invisible. Queries use plain table names, so a table name can come from one schema only.
    exclude: regular expressions for tables that stay hidden even when ticked. None keeps the current ones."""
    rec = get(cid)
    if not rec or not REGISTRY.get(rec["kind"]) or REGISTRY[rec["kind"]].category != "sql":
        raise ConnectorError("Only database connectors have a data scope.")
    cat = catalog_of(rec, refresh=True)
    home = home_schema(rec)
    seen: dict[str, str] = {}
    exposure: dict[str, list[str]] = {}
    table_schemas: dict[str, str] = {}
    for item in selection:
        sch, tbl, cols = item.get("schema"), item.get("table"), item.get("columns")
        if sch not in cat or tbl not in cat[sch]:
            raise ConnectorError(f"Unknown table: {sch}.{tbl}")
        if tbl in seen:
            raise ConnectorError(
                f"The table name '{tbl}' is chosen from both '{seen[tbl]}' and '{sch}'. Agents write plain table "
                f"names, so a name can come from one schema only. Untick one of them.")
        valid = [c["name"] for c in cat[sch][tbl]]
        pick = valid if cols is None else list(cols)
        bad = [c for c in pick if c not in valid]
        if bad:
            raise ConnectorError(f"Unknown column(s) in {sch}.{tbl}: {', '.join(bad)}")
        seen[tbl] = sch
        if pick:
            exposure[tbl] = pick
            if sch != home:
                if not base_ident_ok(sch):
                    raise ConnectorError(f"Schema '{sch}' has characters NeoCortex cannot address. Use letters, digits and underscores.")
                table_schemas[tbl] = sch
    cfg = appdb.jloads(rec["config_json"])
    if table_schemas:
        cfg["table_schemas"] = table_schemas
    else:
        cfg.pop("table_schemas", None)
    if exclude is not None:
        cfg["exclude_tables"] = clean_patterns(exclude)
    with appdb.engine().begin() as c:
        c.execute(update(appdb.connectors).where(appdb.connectors.c.id == cid).values(
            config_json=json.dumps(cfg), exposure_json=json.dumps(exposure)))
    _schema_cache.pop(cid, None)
    return get(cid)


def base_ident_ok(name: str) -> bool:
    from .base import IDENT_RE
    return bool(IDENT_RE.match(name or ""))


OLD_DEMO_WAREHOUSES = ("demo_warehouse", "acme_demo", "freshbite_demo")


def _ensure_wwi(org: str) -> None:
    """The Wide World Importers sample replaces the earlier demo warehouses for this organization.
    Nothing is removed until the sample answers, so a stopped database never leaves an organization with none."""
    from .. import drafting, knowledge, ontology
    if not any(r["kind"] == WwiSample.kind for r in list_all()):
        cid = appdb.new_id()
        with appdb.engine().begin() as c:
            c.execute(insert(appdb.connectors).values(
                id=cid, org_id=org, kind=WwiSample.kind, name=WwiSample.label, config_json="{}", enabled=True,
                access_mode="manual", cloud_approved=True, exposure_json="{}",
                created_at=datetime.now(timezone.utc), created_by="system"))
        try:
            catalog = catalog_of(get(cid), refresh=True)
            set_scope(cid, [{"schema": s, "table": t, "columns": [col["name"] for col in cols]}
                            for s in WwiSample.schemas for t, cols in catalog.get(s, {}).items()])
        except Exception as e:  # noqa: BLE001 - the app still starts; the next start tries again
            log.warning("The sample warehouse is not reachable (%s). Start it with: python engine/setup.py",
                        type(e).__name__)
            delete(cid)
            return
    for r in [r for r in list_all() if r["kind"] in OLD_DEMO_WAREHOUSES]:
        log.info("Removing the old demo warehouse '%s'", r["name"])
        delete(r["id"])
        knowledge.delete_connector_entries(r["id"])
        drafting.delete_connector(r["id"])
        ontology.delete_connector(r["id"])
    for r in list_all():        # the made-up call notes are about the old demo company
        if r["kind"] == "granola" and r["enabled"] and is_synthetic(r):
            set_enabled(r["id"], False)


def ensure_builtin() -> None:
    """Give the organization in scope the demo warehouse, once, with everything exposed (it is synthetic).
    The platform's own Granola key is only ever attached to the default organization."""
    org = tenancy.require()
    if settings.wwi_database_url:
        _ensure_wwi(org)
        return
    platform_key = settings.granola_api_key if org == appdb.get_setting("default_org") else ""
    if any(r["kind"] == "demo_warehouse" for r in list_all()):
        return
    from .. import db
    sch = db.reflect_schema()
    with appdb.engine().begin() as c:
        c.execute(insert(appdb.connectors).values(
            id=appdb.new_id(), org_id=org, kind="demo_warehouse", name="NovaCart demo warehouse", config_json="{}", enabled=True,
            access_mode="manual", cloud_approved=True,
            exposure_json=json.dumps({t: [col["name"] for col in cols] for t, cols in sch.items()}),
            created_at=datetime.now(timezone.utc), created_by="system"))
    if not any(r["kind"] == "granola" for r in list_all()):
        with appdb.engine().begin() as c:
            c.execute(insert(appdb.connectors).values(
                id=appdb.new_id(), org_id=org, kind="granola", name="Granola (sales and CS calls)",
                config_json=json.dumps({"base_url": "https://public-api.granola.ai/v1"}),
                secret_enc=security.encrypt(json.dumps({"api_key": platform_key})) if platform_key else None,
                enabled=True, access_mode="manual", cloud_approved=False, exposure_json="{}",
                created_at=datetime.now(timezone.utc), created_by="system"))
