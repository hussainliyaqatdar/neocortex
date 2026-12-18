"""Organizations. Each one has its own users, connectors, dictionary, metrics, analyses and audit log."""
from __future__ import annotations

from sqlalchemy import func, insert, select, update

from . import appdb, connectors, knowledge, tenancy
from .config import settings

_SCOPED = ("connectors", "runs", "metric_areas", "metrics", "context_docs", "suggestions")
_CATEGORY_KEYS = tuple(f"primary_{c}" for c in ("sql", "calls", "clickstream", "support", "recordings"))


class OrgError(ValueError):
    """Message is safe to show to the internal team."""


def get(oid: str | None) -> dict | None:
    return appdb.get_one(appdb.organizations, id=oid) if oid else None


def list_all() -> list[dict]:
    return appdb.get_all(appdb.organizations, order=appdb.organizations.c.created_at)


def default_id() -> str:
    return appdb.get_setting("default_org")


def _clean(name: str, exclude: str | None = None) -> str:
    name = " ".join((name or "").split())
    if not 2 <= len(name) <= 80:
        raise OrgError("An organization name must be 2 to 80 characters.")
    t = appdb.organizations
    q = select(func.count()).select_from(t).where(func.lower(t.c.name) == name.lower())
    if exclude:
        q = q.where(t.c.id != exclude)
    with appdb.engine().connect() as c:
        if c.execute(q).scalar():
            raise OrgError(f"An organization called '{name}' already exists.")
    return name


def create(name: str, created_by: str | None) -> dict:
    name = _clean(name)
    oid = appdb.new_id()
    with appdb.engine().begin() as c:
        c.execute(insert(appdb.organizations).values(id=oid, name=name, created_by=created_by))
    return get(oid)


def rename(oid: str, name: str) -> dict:
    if not get(oid):
        raise OrgError("Organization not found.")
    name = _clean(name, exclude=oid)
    with appdb.engine().begin() as c:
        c.execute(update(appdb.organizations).where(appdb.organizations.c.id == oid).values(name=name))
    return get(oid)


def demo_data_available() -> bool:
    """The built-in demo warehouse can be given to another organization only when it is the synthetic SQLite data.
    A DATA_DATABASE_URL may point at real data, which belongs to the default organization alone."""
    return settings.data_database_url.startswith("sqlite")


def add_demo_data(oid: str) -> None:
    """The synthetic warehouse, its dictionary and metrics, and the fixture call notes."""
    with tenancy.use(oid):
        connectors.ensure_builtin()
        knowledge.seed()


def replace_old_demo_warehouses() -> None:
    """Where the sample warehouse is set up, organizations still on an earlier demo warehouse move to it."""
    if not settings.wwi_database_url:
        return
    for org in list_all():
        if org["created_by"] == "eval":         # the evaluation suite's own fixtures, which nobody signs in to
            continue
        with tenancy.use(org["id"]):
            if any(r["kind"] in connectors.OLD_DEMO_WAREHOUSES for r in connectors.list_all()):
                add_demo_data(org["id"])


def ensure_default(name: str) -> str:
    """The organization everything belonged to before there were organizations. Created once, and every existing
    row moves into it."""
    oid = default_id()
    if oid and get(oid):
        return oid
    existing = list_all()
    oid = existing[0]["id"] if existing else create(name, "system")["id"]
    with appdb.engine().begin() as c:
        for table in _SCOPED:
            t = appdb.meta.tables[table]
            c.execute(update(t).where(t.c.org_id.is_(None)).values(org_id=oid))
        u = appdb.users
        c.execute(update(u).where(u.c.org_id.is_(None) & u.c.is_staff.is_not(True)).values(org_id=oid))
        # audit entries are hash-chained, so old ones are left as they are and read as this organization's
        last = c.execute(select(func.max(appdb.audit_log.c.seq))).scalar() or 0
    appdb.set_setting("audit_legacy_seq", str(last))
    for key in _CATEGORY_KEYS:
        if (value := appdb.get_setting(key)):
            appdb.set_setting(f"{key}:{oid}", value)
    appdb.set_setting("default_org", oid)
    return oid
