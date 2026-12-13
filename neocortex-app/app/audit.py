"""Append-only audit log with a hash chain (FR-R8).

Every row stores the hash of the previous row, so editing or deleting a row breaks the chain and
`verify()` reports where. This detects tampering. To prevent it, also revoke UPDATE and DELETE on
the table for the app's database user in production (see README). There is no update or delete API."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import threading
from datetime import datetime, timezone

from sqlalchemy import desc, func, insert, select

from . import appdb, tenancy
from .appdb import audit_log as T

AGENT_ID = "neocortex-analyst"
_lock = threading.Lock()
GENESIS = "0" * 64


def _digest(prev: str, ts: str, actor_type: str, user_id, user_email, agent_id, action, resource, decision, detail: str,
            org_id=None) -> str:
    payload = "|".join(str(x) for x in (prev, ts, actor_type, user_id or "", user_email or "", agent_id or "",
                                         action, resource or "", decision, detail))
    if org_id:                          # entries written before organizations existed keep their original hash
        payload += "|" + org_id
    return hashlib.sha256(payload.encode()).hexdigest()


def record(action: str, *, user: dict | None = None, actor_type: str = "user", agent: bool = False,
           resource: str = "", decision: str = "info", org_id: str | None = None, **detail) -> None:
    """Never raises: an audit failure must not take the app down, but it is logged loudly.
    The entry belongs to org_id, else the actor's organization, else the one in scope. Platform actions have none."""
    try:
        ts = datetime.now(timezone.utc).replace(microsecond=0)
        d = json.dumps(detail, default=str, sort_keys=True)[:4000]
        uid, email = (user or {}).get("id"), (user or {}).get("email")
        org = org_id or (user or {}).get("org_id") or tenancy.current()
        agent_id = AGENT_ID if agent else None
        if agent:
            actor_type = "agent"
        with _lock, appdb.engine().begin() as c:
            last = c.execute(select(T.c.hash).order_by(desc(T.c.seq)).limit(1)).scalar()
            prev = last or GENESIS
            h = _digest(prev, ts.isoformat(), actor_type, uid, email, agent_id, action, resource, decision, d, org)
            c.execute(insert(T).values(ts=ts, actor_type=actor_type, user_id=uid, user_email=email, agent_id=agent_id,
                                       action=action, resource=resource[:200], decision=decision, detail_json=d,
                                       prev_hash=prev, hash=h, org_id=org))
    except Exception as e:  # noqa: BLE001
        import logging
        logging.getLogger("neocortex.audit").error("AUDIT WRITE FAILED for %s: %s", action, e)


def _in_org(org: str):
    """An organization's own entries. The default one also owns what was written before organizations existed."""
    own = T.c.org_id == org
    if org == appdb.get_setting("default_org"):
        own = own | (T.c.org_id.is_(None) & (T.c.seq <= int(appdb.get_setting("audit_legacy_seq", "0") or 0)))
    return own


def _filtered(q, user=None, action=None, decision=None, since=None, until=None, text=None):
    q = q.where(_in_org(tenancy.require()))
    if user:
        q = q.where(T.c.user_email.ilike(f"%{user}%"))
    if action:
        q = q.where(T.c.action.ilike(f"{action}%"))
    if decision:
        q = q.where(T.c.decision == decision)
    if since:
        q = q.where(T.c.ts >= since)
    if until:
        q = q.where(T.c.ts <= until)
    if text:
        q = q.where(T.c.resource.ilike(f"%{text}%") | T.c.detail_json.ilike(f"%{text}%"))
    return q


def query(limit: int = 100, offset: int = 0, **flt) -> dict:
    with appdb.engine().connect() as c:
        total = c.execute(_filtered(select(func.count()).select_from(T), **flt)).scalar() or 0
        rows = c.execute(_filtered(select(T), **flt).order_by(desc(T.c.seq)).limit(limit).offset(offset)).fetchall()
    items = []
    for r in rows:
        m = dict(r._mapping)
        m["ts"] = m["ts"].isoformat() if m["ts"] else None
        m["detail"] = appdb.jloads(m.pop("detail_json"))
        items.append(m)
    return {"total": total, "items": items}


def for_run(run_id: str) -> list[dict]:
    """Every entry tied to one analysis, oldest first. Run events name it as the resource, tool calls in the detail."""
    cond = (T.c.resource == run_id) | T.c.detail_json.like(f'%"run": "{run_id}"%')
    with appdb.engine().connect() as c:
        rows = c.execute(select(T).where(cond).order_by(T.c.seq)).fetchall()
    return [{"seq": r.seq, "ts": r.ts.isoformat() + ("" if r.ts.tzinfo else "+00:00"), "actor_type": r.actor_type,
             "user_email": r.user_email, "agent_id": r.agent_id, "action": r.action, "resource": r.resource,
             "decision": r.decision, "detail": appdb.jloads(r.detail_json), "hash": r.hash} for r in rows]


def export_csv(**flt) -> str:
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["seq", "time", "actor", "user", "agent", "action", "resource", "decision", "detail", "hash"])
    for it in query(limit=100000, **flt)["items"]:
        w.writerow([it["seq"], it["ts"], it["actor_type"], it["user_email"] or "", it["agent_id"] or "", it["action"],
                    it["resource"] or "", it["decision"], json.dumps(it["detail"], sort_keys=True), it["hash"]])
    return out.getvalue()


def verify() -> dict:
    """Walk the whole chain. Returns ok plus the first broken seq, if any."""
    with appdb.engine().connect() as c:
        rows = c.execute(select(T).order_by(T.c.seq)).fetchall()
    prev = GENESIS
    for r in rows:
        ts = r.ts.replace(tzinfo=timezone.utc) if r.ts.tzinfo is None else r.ts.astimezone(timezone.utc)
        expect = _digest(prev, ts.isoformat(), r.actor_type, r.user_id, r.user_email, r.agent_id, r.action,
                         r.resource, r.decision, r.detail_json, r.org_id)
        if r.prev_hash != prev or r.hash != expect:
            return {"ok": False, "checked": len(rows), "broken_at": r.seq}
        prev = r.hash
    return {"ok": True, "checked": len(rows), "broken_at": None}
