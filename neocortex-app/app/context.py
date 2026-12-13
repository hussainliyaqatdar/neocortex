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
    from . import knowledge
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
    lines.append("")
    lines.append("APPROVED METRICS:")
    for m in knowledge.approved_metrics():
        extra = f" Caveat: {m['caveat']}" if m["caveat"] else ""
        lines.append(f"  - {m['name']}{' (' + m['area'] + ')' if m['area'] else ''}: {' '.join(str(m['definition']).split())}{extra}")
    from . import connectors
    rec = connectors.get(role.sql_connector_id) if role.sql_connector_id else None
    if rec and rec["kind"] == "demo_warehouse":          # these notes describe the demo company only
        lines.append("")
        lines.append("BUSINESS NOTES:")
        for n in dictionary()["business_notes"]:
            lines.append(f"  - {n}")
    return "\n".join(lines)
