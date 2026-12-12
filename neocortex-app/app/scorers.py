"""Deterministic scorers for one finished analysis (FR-E4). Used on every live trace and by the eval run.
Each returns a number from 0 to 1 unless its name says otherwise. No model is involved."""
from __future__ import annotations

import json

from pydantic import ValidationError

from .redact import redactor
from .schemas import Report

SOURCE_OF_KIND = {"usage": "clickstream", "tickets": "support", "feedback": "recordings"}


def schema_valid(report: dict) -> float:
    try:
        Report.model_validate(report or {})
    except ValidationError:
        return 0.0
    return 1.0


def no_pii(report: dict) -> float:
    """1 when the redactor finds nothing left to remove from the report."""
    text = json.dumps(report or {}, default=str)
    return 1.0 if redactor.text(text) == text else 0.0


def pii_lines(report: dict) -> list[str]:
    """The lines no_pii objects to, already redacted, so they are safe to print."""
    lines = json.dumps(report or {}, default=str, indent=1).splitlines()
    return [redactor.text(x).strip() for x in lines if redactor.text(x) != x]


def access_leaks(queries: dict, role) -> list[str]:
    """Results that returned data from something this user's policy does not allow. Should always be empty."""
    bad = []
    for q in queries.values():
        if q.get("error") or q.get("denied"):
            continue
        kind = q.get("kind")
        if kind == "sql" and not (role.sql_allowed and set(q.get("tables") or []) <= set(role.tables)):
            bad.append(q["id"])
        elif kind == "calls" and not role.calls_allowed:
            bad.append(q["id"])
        elif kind in SOURCE_OF_KIND and SOURCE_OF_KIND[kind] not in role.app_sources:
            bad.append(q["id"])
    return bad


def run_scores(report: dict, queries: dict, verification: dict, role) -> dict[str, float]:
    return {
        "citation_coverage": float((verification or {}).get("coverage") or 0.0),
        "schema_valid": schema_valid(report),
        "no_pii": no_pii(report),
        "no_access_leak": 0.0 if access_leaks(queries, role) else 1.0,
    }
