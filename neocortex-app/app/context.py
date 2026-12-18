"""Loads the context layer (dictionary and metrics) and the simulated role policy."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import yaml

CTX_DIR = Path(__file__).resolve().parent / "context"


@lru_cache(maxsize=1)
def dictionary() -> dict:
    return yaml.safe_load((CTX_DIR / "dictionary.yaml").read_text(encoding="utf-8"))


def schema_for_role(role, reflected: dict[str, list[dict]]) -> str:
    """Compact, role-filtered schema text for the model. Tables whose dictionary entry is a Draft are hidden;
    tables with no entry yet are shown as undocumented. Metrics are approved ones only."""
    from . import connectors, knowledge, metricsql
    entries = knowledge.table_entries(role.sql_connector_id) if role.sql_connector_id else {}
    lines = []
    for t, cols in reflected.items():
        sch = role.schema_of.get(t, role.home_schema)
        entry = entries.get((sch, t))
        if t not in role.tables or (entry is not None and entry.get("status") != "Approved"):
            continue
        denied = role.denied_columns.get(t, frozenset())
        masked = role.masked_columns.get(t, {})
        where = f" (schema {sch})" if sch != role.home_schema else ""
        lines.append(f"TABLE {t}{where}: {entry['description'] if entry and entry['description'] else 'no description yet (not in the data dictionary)'}")
        for c in cols:
            if c["name"] in denied:
                continue
            desc = (entry or {}).get("columns", {}).get(c["name"], {}).get("description", "")
            if c["name"] in masked:
                desc = (desc + " " if desc else "") + f"(values are {masked[c['name']]}ed for your role)"
            lines.append(f"  - {c['name']} ({c['type']}): {desc}")
    rel = knowledge.relationship_lines(role.sql_connector_id, {t for t in reflected if t in role.tables})
    if rel:
        lines.append("")
        lines += rel
    lines.append("")
    lines.append("APPROVED METRICS (the only business metrics and KPIs this organization has defined):")
    metrics = knowledge.approved_metrics()
    if not metrics:
        lines.append("  (none defined yet)")
    rec = connectors.get(role.sql_connector_id) if role.sql_connector_id else None
    for m in metrics:
        extra = f" Caveat: {m['caveat']}" if m["caveat"] else ""
        lines.append(f"  - {m['name']}{' (' + m['area'] + ')' if m['area'] else ''}: {' '.join(str(m['definition']).split())}{extra}")
        if m["sql"] and rec and m["connector_id"] == rec["id"]:
            query = metricsql.for_agent(role, m["sql"], connectors.dialect_of(rec))
            if query:
                lines.append(f"    Reference SQL (start from this; change only filters, grouping and dates): {query}")
            else:
                lines.append("    (Its reference SQL reads data this person cannot see. Do not reconstruct it.)")
    if rec and rec["kind"] == "demo_warehouse":          # these notes describe the demo company only
        lines.append("")
        lines.append("BUSINESS NOTES:")
        for n in dictionary()["business_notes"]:
            lines.append(f"  - {n}")
    elif rec and rec["kind"] == "wwi_sample":
        lines += ["", "BUSINESS NOTES:"] + [f"  - {n}" for n in (
            "Wide World Importers is a wholesale distributor. Its data runs from 2013-01-01 to 2016-05-31, so treat "
            "2016-05-31 as today.",
            "Amounts are in US dollars. invoicelines.extendedprice includes tax, and invoicelines.lineprofit is profit "
            "before tax.",
            "Tables ending in _archive hold earlier versions of records. Do not count them as current records.")]
    elif rec and rec["kind"] == "freshbite_demo":
        from . import freshbite
        lines += ["", "BUSINESS NOTES:"] + [f"  - {n}" for n in freshbite.NOTES]
    return "\n".join(lines)
