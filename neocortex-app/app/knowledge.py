"""The context layer the agent reads: the data dictionary (per connector, schema and table) and metric
definitions grouped by business area. Stored in the app database and edited in Admin.

Rules (the agent only trusts approved entries):
- A table or metric is Draft until someone approves it. Agents see Approved metrics only, and hide tables whose
  dictionary entry is Draft. A table with no entry yet is still shown, marked as undocumented.
- Editing the wording of an Approved metric without the approve permission sends it back to Draft."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import delete, func, insert, select, update

from . import appdb, tenancy

STATUSES = ("Draft", "Approved")


class KnowledgeError(ValueError):
    """Message is safe to show to an admin."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt) -> str | None:
    return dt.isoformat() if dt else None


# ------------------------------------------------------------------------------ data dictionary
def table_entries(cid: str) -> dict[tuple[str, str], dict]:
    """{(schema, table): {description, status, columns: {name: {description, pii}}, updated_at, updated_by}}"""
    out: dict[tuple[str, str], dict] = {}
    with appdb.engine().connect() as c:
        for r in c.execute(select(appdb.dict_tables).where(appdb.dict_tables.c.connector_id == cid)):
            out[(r.schema_name, r.table_name)] = {"description": r.description, "status": r.status, "columns": {},
                                                   "updated_at": _iso(r.updated_at), "updated_by": r.updated_by}
        for r in c.execute(select(appdb.dict_columns).where(appdb.dict_columns.c.connector_id == cid)):
            e = out.get((r.schema_name, r.table_name))
            if e is not None:
                e["columns"][r.column_name] = {"description": r.description, "pii": bool(r.pii)}
    return out


def table_entry(cid: str | None, schema: str, table: str) -> dict | None:
    return table_entries(cid).get((schema, table)) if cid else None


def documented_tables(cid: str | None) -> set[str]:
    return {t for (_s, t) in table_entries(cid)} if cid else set()


def save_table(cid: str, schema: str, table: str, *, description: str, status: str, columns: dict[str, dict],
               user_email: str | None) -> dict:
    description = (description or "").strip()
    if len(description) > 2000:
        raise KnowledgeError("A table description can be up to 2000 characters.")
    if status not in STATUSES:
        raise KnowledgeError("Status must be Draft or Approved.")
    now = _now()
    with appdb.engine().begin() as c:
        c.execute(delete(appdb.dict_tables).where(
            (appdb.dict_tables.c.connector_id == cid) & (appdb.dict_tables.c.schema_name == schema)
            & (appdb.dict_tables.c.table_name == table)))
        c.execute(insert(appdb.dict_tables).values(
            connector_id=cid, schema_name=schema, table_name=table, description=description, status=status,
            updated_at=now, updated_by=user_email))
        c.execute(delete(appdb.dict_columns).where(
            (appdb.dict_columns.c.connector_id == cid) & (appdb.dict_columns.c.schema_name == schema)
            & (appdb.dict_columns.c.table_name == table)))
        rows = []
        for name, v in (columns or {}).items():
            d = str((v or {}).get("description") or "").strip()
            pii = bool((v or {}).get("pii"))
            if len(d) > 1000:
                raise KnowledgeError(f"The description of column {name} can be up to 1000 characters.")
            if d or pii:
                rows.append({"connector_id": cid, "schema_name": schema, "table_name": table, "column_name": name,
                             "description": d, "pii": pii})
        if rows:
            c.execute(insert(appdb.dict_columns), rows)
    return table_entries(cid)[(schema, table)]


def delete_connector_entries(cid: str) -> None:
    with appdb.engine().begin() as c:
        c.execute(delete(appdb.dict_columns).where(appdb.dict_columns.c.connector_id == cid))
        c.execute(delete(appdb.dict_tables).where(appdb.dict_tables.c.connector_id == cid))


# ------------------------------------------------------------------------------ metrics by business area
def _area_public(a: dict, ms: list[dict]) -> dict:
    return {"id": a["id"], "name": a["name"], "description": a["description"], "position": a["position"],
            "metrics": [_metric_public(m) for m in ms]}


def _metric_public(m: dict) -> dict:
    return {"id": m["id"], "area_id": m["area_id"], "name": m["name"], "definition": m["definition"],
            "status": m["status"], "owner": m["owner"], "grain": m["grain"], "caveat": m["caveat"],
            "sql": m.get("sql") or "", "connector_id": m.get("connector_id") or "",
            "updated_at": _iso(m.get("updated_at")), "updated_by": m.get("updated_by")}


def _mine(table, **where) -> list[dict]:
    """Rows of the organization in scope. None in scope means none."""
    org = tenancy.current()
    return appdb.get_all(table, order=where.pop("order", None), org_id=org, **where) if org else []


def _one(table, row_id: str) -> dict | None:
    rows = _mine(table, id=row_id)
    return rows[0] if rows else None


def list_areas() -> list[dict]:
    areas = _mine(appdb.metric_areas, order=appdb.metric_areas.c.position)
    ms = _mine(appdb.metrics_table, order=appdb.metrics_table.c.name)
    return [_area_public(a, [m for m in ms if m["area_id"] == a["id"]]) for a in areas]


def _clean_name(value: str, what: str, lo: int, hi: int) -> str:
    v = " ".join((value or "").split())
    if not lo <= len(v) <= hi:
        raise KnowledgeError(f"{what} must be {lo} to {hi} characters.")
    return v


def create_area(name: str, description: str, user_email: str | None) -> dict:
    name = _clean_name(name, "A business area name", 2, 60)
    org = tenancy.require()
    t = appdb.metric_areas
    with appdb.engine().begin() as c:
        if c.execute(select(func.count()).select_from(t).where(
                (func.lower(t.c.name) == name.lower()) & (t.c.org_id == org))).scalar():
            raise KnowledgeError(f"A business area called '{name}' already exists.")
        pos = (c.execute(select(func.max(t.c.position)).where(t.c.org_id == org)).scalar() or 0) + 1
        aid = appdb.new_id()
        c.execute(insert(t).values(id=aid, org_id=org, name=name, description=(description or "").strip()[:500],
                                   position=pos, created_at=_now(), created_by=user_email))
    return _area_public(appdb.get_one(appdb.metric_areas, id=aid), [])


def update_area(aid: str, *, name: str | None, description: str | None) -> dict:
    a = _one(appdb.metric_areas, aid)
    if not a:
        raise KnowledgeError("Business area not found.")
    vals: dict = {}
    if name is not None:
        name = _clean_name(name, "A business area name", 2, 60)
        with appdb.engine().connect() as c:
            if c.execute(select(func.count()).select_from(appdb.metric_areas).where(
                    (func.lower(appdb.metric_areas.c.name) == name.lower()) & (appdb.metric_areas.c.id != aid)
                    & (appdb.metric_areas.c.org_id == tenancy.require()))).scalar():
                raise KnowledgeError(f"A business area called '{name}' already exists.")
        vals["name"] = name
    if description is not None:
        vals["description"] = description.strip()[:500]
    if vals:
        with appdb.engine().begin() as c:
            c.execute(update(appdb.metric_areas).where(appdb.metric_areas.c.id == aid).values(**vals))
    a = appdb.get_one(appdb.metric_areas, id=aid)
    return _area_public(a, appdb.get_all(appdb.metrics_table, area_id=aid))


def delete_area(aid: str) -> None:
    a = _one(appdb.metric_areas, aid)
    if not a:
        raise KnowledgeError("Business area not found.")
    n = len(appdb.get_all(appdb.metrics_table, area_id=aid))
    if n:
        raise KnowledgeError(f"'{a['name']}' still has {n} metric(s). Move or delete them first.")
    with appdb.engine().begin() as c:
        c.execute(delete(appdb.metric_areas).where(appdb.metric_areas.c.id == aid))


def _name_taken(name: str, exclude_id: str | None = None) -> bool:
    with appdb.engine().connect() as c:
        q = select(func.count()).select_from(appdb.metrics_table).where(
            (func.lower(appdb.metrics_table.c.name) == name.lower()) & (appdb.metrics_table.c.org_id == tenancy.require()))
        if exclude_id:
            q = q.where(appdb.metrics_table.c.id != exclude_id)
        return bool(c.execute(q).scalar())


def _check_metric_fields(v: dict) -> dict:
    out = {}
    if "name" in v:
        out["name"] = _clean_name(v["name"], "A metric name", 2, 80)
    if "definition" in v:
        d = (v["definition"] or "").strip()
        if not 5 <= len(d) <= 2000:
            raise KnowledgeError("The definition must be 5 to 2000 characters. Say how it is calculated.")
        out["definition"] = d
    for k, hi in (("owner", 120), ("grain", 60), ("caveat", 1000)):
        if k in v:
            out[k] = (v[k] or "").strip()[:hi]
    if "sql" in v:                                    # checked against the warehouse by the caller (metricsql)
        q = (v["sql"] or "").strip()
        if len(q) > 4000:
            raise KnowledgeError("The SQL can be up to 4000 characters.")
        out["sql"] = q or None
        if not q:
            out["connector_id"] = None
        elif "connector_id" in v:
            out["connector_id"] = v["connector_id"]
    if "status" in v:
        if v["status"] not in STATUSES:
            raise KnowledgeError("Status must be Draft or Approved.")
        out["status"] = v["status"]
    return out


def create_metric(area_id: str, v: dict, *, user_email: str | None, can_approve: bool) -> dict:
    if not _one(appdb.metric_areas, area_id):
        raise KnowledgeError("Business area not found.")
    f = _check_metric_fields({"status": "Draft", "owner": "", "grain": "", "caveat": "", **v})
    if "name" not in f or "definition" not in f:
        raise KnowledgeError("A metric needs a name and a definition.")
    if _name_taken(f["name"]):
        raise KnowledgeError(f"A metric called '{f['name']}' already exists. Metric names are unique across business areas.")
    if f["status"] == "Approved" and not can_approve:
        raise KnowledgeError("You can add a metric as a draft. Someone with the approve permission must approve it.")
    mid = appdb.new_id()
    with appdb.engine().begin() as c:
        c.execute(insert(appdb.metrics_table).values(id=mid, org_id=tenancy.require(), area_id=area_id, updated_at=_now(),
                                                     updated_by=user_email, **f))
    return _metric_public(appdb.get_one(appdb.metrics_table, id=mid))


def update_metric(mid: str, v: dict, *, user_email: str | None, can_approve: bool) -> dict:
    m = _one(appdb.metrics_table, mid)
    if not m:
        raise KnowledgeError("Metric not found.")
    f = _check_metric_fields({k: val for k, val in v.items() if k != "area_id"})
    if "name" in f and _name_taken(f["name"], exclude_id=mid):
        raise KnowledgeError(f"A metric called '{f['name']}' already exists.")
    if "area_id" in v and v["area_id"] != m["area_id"]:
        if not _one(appdb.metric_areas, v["area_id"]):
            raise KnowledgeError("Business area not found.")
        f["area_id"] = v["area_id"]
    if not can_approve:
        if f.get("status") == "Approved" and m["status"] != "Approved":
            raise KnowledgeError("Only someone with the approve permission can approve a metric.")
        reworded = any(k in f and f[k] != m[k] for k in ("name", "definition", "grain", "caveat", "sql"))
        if m["status"] == "Approved" and reworded:
            f["status"] = "Draft"              # new wording needs a fresh approval before agents use it
    with appdb.engine().begin() as c:
        c.execute(update(appdb.metrics_table).where(appdb.metrics_table.c.id == mid).values(
            updated_at=_now(), updated_by=user_email, **f))
    return _metric_public(appdb.get_one(appdb.metrics_table, id=mid))


def delete_metric(mid: str) -> dict:
    m = _one(appdb.metrics_table, mid)
    if not m:
        raise KnowledgeError("Metric not found.")
    with appdb.engine().begin() as c:
        c.execute(delete(appdb.metrics_table).where(appdb.metrics_table.c.id == mid))
    return m


def approved_metrics() -> list[dict]:
    """What the agent is told: approved metrics with their business area."""
    areas = {a["id"]: a["name"] for a in _mine(appdb.metric_areas)}
    return [{"name": m["name"], "definition": m["definition"], "caveat": m["caveat"], "grain": m["grain"],
             "area": areas.get(m["area_id"], ""), "sql": m["sql"] or "", "connector_id": m["connector_id"] or ""}
            for m in _mine(appdb.metrics_table, order=appdb.metrics_table.c.name) if m["status"] == "Approved"]


def relationship_lines(cid: str | None, visible: set[str]) -> list[str]:
    """How the tables join, as found by the ontology run, for the agent. Empty when no run has happened yet, so a missing
    list is never mistaken for 'these tables have no relationships'."""
    if not cid or not appdb.get_all(appdb.onto_tables, connector_id=cid):
        return []
    rows = [r for r in appdb.get_all(appdb.onto_relationships, order=appdb.onto_relationships.c.from_table, connector_id=cid)
            if r["status"] != "Rejected" and r["from_table"] in visible and r["to_table"] in visible]
    lines = ["RELATIONSHIPS (declared or inferred from names and values; join only on these):"]
    for r in rows:
        extra = ", ".join(x for x in (r["cardinality"], f"{r['confidence']} confidence", f"{r['match_pct']}% of values match"
                                      if r["match_pct"] is not None else "") if x)
        lines.append(f"  - {r['from_table']}.{r['from_column']} -> {r['to_table']}.{r['to_column']} ({extra})")
    linked = {r["from_table"] for r in rows} | {r["to_table"] for r in rows}
    alone = sorted(t for t in visible if t not in linked)
    if alone:
        lines.append("TABLES WITH NO KNOWN RELATIONSHIP TO ANY OTHER TABLE (do not join them to anything or guess a link): "
                     + ", ".join(alone))
    return lines


# ------------------------------------------------------------------------------ first-run seed
def _drop_seeded() -> None:
    """Remove the shipped NovaCart metrics. Anything a person wrote or edited stays."""
    from . import connectors
    real = {r["id"] for r in connectors.list_all()}
    for m in _mine(appdb.metrics_table):
        if m["updated_by"] == "system" and m["connector_id"] not in real:
            delete_metric(m["id"])
    used = {m["area_id"] for m in _mine(appdb.metrics_table)}
    with appdb.engine().begin() as c:
        for a in _mine(appdb.metric_areas):
            if a["created_by"] == "system" and a["id"] not in used:
                c.execute(delete(appdb.metric_areas).where(appdb.metric_areas.c.id == a["id"]))

_AREA_OF = {"shipping_step_abandonment": "Product", "checkout_conversion": "Product", "high_shipping_fee": "Product",
            "average_order_value": "Finance"}


def seed() -> None:
    """Fill the empty context layer of the organization in scope from the shipped YAML (the NovaCart demo).
    Never touches existing content."""
    from . import connectors
    from .config import settings
    from .context import dictionary
    if settings.wwi_database_url:          # the built-in metrics describe the old demo company, not this warehouse
        _drop_seeded()
        return
    d = dictionary()
    demo = next((r for r in connectors.list_all() if r["kind"] == "demo_warehouse"), None)
    if demo and not table_entries(demo["id"]):
        home = connectors.home_schema(demo)
        for t, v in d["tables"].items():
            save_table(demo["id"], home, t, description=v["description"], status=v["status"],
                       columns={c: {"description": cv["description"], "pii": bool(cv.get("pii"))}
                                for c, cv in v["columns"].items()}, user_email="system")
    if not _mine(appdb.metric_areas):
        ids: dict[str, str] = {}
        for m in d["metrics"]:
            area = _AREA_OF.get(m["name"], "General")
            if area not in ids:
                ids[area] = create_area(area, "", "system")["id"]
            create_metric(ids[area], {"name": m["name"], "definition": " ".join(str(m["definition"]).split()),
                                      "status": m["status"], "owner": m.get("owner", ""), "grain": m.get("grain", ""),
                                      "caveat": m.get("caveat", "")}, user_email="system", can_approve=True)
