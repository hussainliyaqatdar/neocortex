"""Agent tools. Every call goes through the gateway checks here: role policy, SQL guard,
row caps, PII redaction, evidence logging. Agents never touch a source directly."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

from agents import RunContextWrapper, function_tool
from pydantic import BaseModel, Field

from . import db, granola, sandbox, sqlguard
from .config import settings
from .context import Role, schema_for_role
from .redact import redactor
from .runs import Run

MODEL_ROWS = 60  # rows shown to the model per query. The evidence drawer keeps up to 50.
NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")


@dataclass
class ToolCtx:
    run: Run
    role: Role
    tool_calls: int = 0


class Finding(BaseModel):
    id: str = Field(description="Short id such as F1, F2")
    source: str = Field(description="One of: usage, orders, tickets, calls, computed")
    statement: str = Field(description="One plain sentence stating the finding")
    value: float | None = Field(default=None, description="The key number in the statement, if any")
    query_id: str = Field(description="The Q, C, or P id that produced this finding")


def _guard_calls(ctx: ToolCtx) -> None:
    ctx.tool_calls += 1
    if ctx.tool_calls > settings.max_tool_calls:
        raise RuntimeError("Tool call limit reached for this run. Submit your findings now.")


def _numbers(rows: list[list]) -> list[float]:
    out: list[float] = []
    for r in rows:
        for v in r:
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                out.append(float(v))
    return out


@function_tool(strict_mode=False)
def get_schema(ctx: RunContextWrapper[ToolCtx]) -> str:
    """Return the tables, columns, approved metric definitions, and business notes you may use."""
    c = ctx.context
    _guard_calls(c)
    c.run.emit("tool", name="get_schema", status="done", label="Read approved data dictionary")
    return schema_for_role(c.role, db.reflect_schema())


@function_tool(strict_mode=False)
def run_sql(ctx: RunContextWrapper[ToolCtx], query: str, purpose: str) -> str:
    """Run one read-only SELECT against the product warehouse. Returns columns and rows plus a query id.

    Args:
        query: A single SELECT statement. Use plain table names, explicit columns, and standard SQL.
        purpose: One short sentence saying what this query is for.
    """
    c = ctx.context
    _guard_calls(c)
    run = c.run
    qid = run.next_id("Q")
    if not c.role.sql_allowed:
        run.emit("tool", name="run_sql", status="denied", id=qid, label=f"Denied: {purpose}")
        return json.dumps({"error": "Your role cannot query the warehouse."})
    run.emit("tool", name="run_sql", status="running", id=qid, label=purpose)
    try:
        g = sqlguard.validate(
            query, settings.data_dialect, set(c.role.tables),
            {t: set(cols) for t, cols in c.role.denied_columns.items()}, max_rows=settings.sql_max_rows,
        )
        res = db.run_readonly(g.sql, settings.sql_max_rows, settings.sql_timeout_s)
    except sqlguard.SQLRejected as e:
        run.queries[qid] = {"id": qid, "kind": "sql", "title": purpose, "input": query, "error": str(e),
                            "columns": [], "rows": [], "row_count": 0, "ms": 0, "numbers": [], "denied": True}
        run.emit("tool", name="run_sql", status="rejected", id=qid, label=purpose, detail=str(e))
        return json.dumps({"query_id": qid, "error": str(e)})
    except Exception as e:  # noqa: BLE001 - surfaced to the model so it can fix the query
        msg = str(e).splitlines()[0][:300]
        run.queries[qid] = {"id": qid, "kind": "sql", "title": purpose, "input": query, "error": msg,
                            "columns": [], "rows": [], "row_count": 0, "ms": 0, "numbers": []}
        run.emit("tool", name="run_sql", status="error", id=qid, label=purpose, detail=msg)
        return json.dumps({"query_id": qid, "error": f"Query failed: {msg}"})

    rows = redactor.obj(res["rows"])
    run.queries[qid] = {
        "id": qid, "kind": "sql", "title": purpose, "input": query, "columns": res["columns"],
        "rows": rows[:50], "row_count": len(rows), "truncated": res["truncated"], "ms": res["ms"],
        "numbers": _numbers(rows), "tables": sorted(g.tables),
    }
    run.emit("tool", name="run_sql", status="done", id=qid, label=purpose, rows=len(rows), ms=res["ms"])
    return json.dumps({"query_id": qid, "columns": res["columns"], "rows": rows[:MODEL_ROWS],
                       "row_count": len(rows), "truncated": res["truncated"]}, default=str)


@function_tool(strict_mode=False)
def search_call_notes(ctx: RunContextWrapper[ToolCtx], keywords: list[str], limit: int = 5) -> str:
    """Search Sales and CS call notes (Granola) for keywords. Returns redacted excerpts and a call id.

    Args:
        keywords: Words or short phrases to look for, for example ["shipping", "checkout"].
        limit: Maximum notes to return (1 to 8).
    """
    c = ctx.context
    _guard_calls(c)
    run = c.run
    cid = run.next_id("C")
    label = "Search call notes: " + ", ".join(keywords)[:60]
    if not c.role.calls_allowed:
        run.emit("tool", name="search_call_notes", status="denied", id=cid, label="Denied: call notes")
        return json.dumps({"error": "Your role cannot read call notes."})
    run.emit("tool", name="search_call_notes", status="running", id=cid, label=label)
    try:
        res = granola.search_notes(keywords, limit)
    except Exception as e:  # noqa: BLE001
        run.queries[cid] = {"id": cid, "kind": "calls", "title": label, "input": ", ".join(keywords),
                            "error": str(e)[:200], "columns": [], "rows": [], "row_count": 0, "ms": 0, "numbers": []}
        run.emit("tool", name="search_call_notes", status="error", id=cid, label=label, detail=str(e)[:200])
        return json.dumps({"call_id": cid, "error": f"Call search failed: {str(e)[:200]}"})
    rows = [[r["note_id"], r["title"], r["created_at"], r["summary"], " | ".join(e["text"] for e in r["excerpts"])]
            for r in res["results"]]
    run.queries[cid] = {
        "id": cid, "kind": "calls", "title": label, "input": ", ".join(keywords),
        "columns": ["note_id", "title", "created_at", "summary", "excerpts"], "rows": rows,
        "row_count": len(rows), "ms": 0, "mode": res["mode"],
        "numbers": [float(res["notes_matched"]), float(res["notes_scanned"])],
        "meta": {"notes_scanned": res["notes_scanned"], "notes_matched": res["notes_matched"]},
    }
    run.emit("tool", name="search_call_notes", status="done", id=cid, label=label, rows=len(rows))
    return json.dumps({"call_id": cid, "notes_scanned": res["notes_scanned"], "notes_matched": res["notes_matched"],
                       "results": res["results"]}, default=str)


@function_tool(strict_mode=False)
def run_python(ctx: RunContextWrapper[ToolCtx], code: str, inputs_json: str = "{}") -> str:
    """Run short Python for arithmetic (sizing, rates, ranges). Only math, statistics, json, and a few
    standard modules are allowed. Read inputs from the dict `data`. Print results as JSON.

    Args:
        code: Python code. Use print() for output.
        inputs_json: JSON object with numbers from earlier queries, available as `data`.
    """
    c = ctx.context
    _guard_calls(c)
    run = c.run
    pid = run.next_id("P")
    run.emit("tool", name="run_python", status="running", id=pid, label="Compute with Python")
    try:
        data = json.loads(inputs_json or "{}")
        if not isinstance(data, dict):
            raise ValueError("inputs_json must be a JSON object")
    except (ValueError, json.JSONDecodeError) as e:
        return json.dumps({"python_id": pid, "error": f"Bad inputs_json: {e}"})
    res = sandbox.run_python(code, data)
    nums = [float(x) for x in NUM_RE.findall(res.get("stdout") or "")][:200]
    run.queries[pid] = {
        "id": pid, "kind": "python", "title": "Computation", "input": code, "inputs": data,
        "columns": ["stdout"], "rows": [[res.get("stdout") or ""]], "row_count": 1, "ms": 0,
        "numbers": nums, "error": res.get("error"),
    }
    run.emit("tool", name="run_python", status="done" if res["ok"] else "error", id=pid,
             label="Compute with Python", detail=res.get("error"))
    return json.dumps({"python_id": pid, **res})


@function_tool(strict_mode=False)
def submit_findings(ctx: RunContextWrapper[ToolCtx], findings: list[Finding]) -> str:
    """Submit your final evidence list. Call this once when you have enough evidence.

    Args:
        findings: Each finding states one fact, the key number, and the query id that produced it.
    """
    c = ctx.context
    _guard_calls(c)
    c.run.findings = [f.model_dump() for f in findings]
    c.run.emit("tool", name="submit_findings", status="done", label=f"Submitted {len(findings)} findings")
    return json.dumps({"ok": True, "count": len(findings)})


ANALYST_TOOLS = [get_schema, run_sql, search_call_notes, run_python, submit_findings]
