"""Loads the context layer (dictionary and metrics) and the simulated role policy."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml

CTX_DIR = Path(__file__).resolve().parent / "context"


@lru_cache(maxsize=1)
def dictionary() -> dict:
    return yaml.safe_load((CTX_DIR / "dictionary.yaml").read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def policy() -> dict:
    return yaml.safe_load((CTX_DIR / "policy.yaml").read_text(encoding="utf-8"))["roles"]


@dataclass(frozen=True)
class Role:
    key: str
    label: str
    description: str
    can_admin: bool
    tables: frozenset[str]
    denied_columns: dict[str, frozenset[str]]
    sql_allowed: bool
    calls_allowed: bool


def get_role(key: str) -> Role:
    roles = policy()
    r = roles.get(key) or roles["pm"]
    key = key if key in roles else "pm"
    return Role(
        key=key,
        label=r["label"],
        description=r["description"],
        can_admin=bool(r.get("can_admin")),
        tables=frozenset(r["tables"]),
        denied_columns={t: frozenset(c) for t, c in (r.get("denied_columns") or {}).items()},
        sql_allowed=bool(r["sources"].get("sql")),
        calls_allowed=bool(r["sources"].get("calls")),
    )


def all_roles() -> list[dict]:
    return [{"key": k, **{kk: v[kk] for kk in ("label", "description", "can_admin")},
             "tables": v["tables"], "denied_columns": v.get("denied_columns") or {},
             "sources": v["sources"]} for k, v in policy().items()]


def schema_for_role(role: Role, reflected: dict[str, list[dict]]) -> str:
    """Compact, role-filtered schema text for the model: approved dictionary entries only."""
    d = dictionary()["tables"]
    lines = []
    for t, cols in reflected.items():
        if t not in role.tables or d.get(t, {}).get("status") != "Approved":
            continue
        denied = role.denied_columns.get(t, frozenset())
        lines.append(f"TABLE {t}: {d[t]['description']}")
        for c in cols:
            if c["name"] in denied:
                continue
            desc = d[t]["columns"].get(c["name"], {}).get("description", "")
            lines.append(f"  - {c['name']} ({c['type']}): {desc}")
    lines.append("")
    lines.append("APPROVED METRICS:")
    for m in dictionary()["metrics"]:
        if m["status"] == "Approved":
            lines.append(f"  - {m['name']}: {' '.join(str(m['definition']).split())}")
    lines.append("")
    lines.append("BUSINESS NOTES:")
    for n in dictionary()["business_notes"]:
        lines.append(f"  - {n}")
    return "\n".join(lines)
