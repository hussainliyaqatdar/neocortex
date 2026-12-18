"""Agent tools. Every call goes through the gateway checks here: role policy, SQL guard,
row caps, PII redaction, evidence logging. Agents never touch a source directly.

Code mode (FR-A5): run_code lets a specialist write a script that calls the same gateway functions. Rows stay
inside the script. Only what it prints, capped, goes back to the model."""
from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass

from agents import RunContextWrapper, function_tool
from pydantic import BaseModel, Field

from . import audit, connectors, sandbox, sqlguard, tracing
from .config import settings
from .context import schema_for_role
from .policy import EffectivePolicy
from .redact import redactor
from .runs import Run

MODEL_ROWS = 60  # rows shown to the model per query. The evidence drawer keeps up to 50.
CODE_OUTPUT = 3000     # characters of a script's output the model sees
USAGE_OUTPUT = 8000    # characters of an analytics tool's reply the model sees
NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")


def _rec(action: str, **kw) -> None:
    """Audit the gateway decision and also write it on the active trace span, so a reviewer of the trace sees
    what the agent was allowed to do and why (allow, deny, masked columns, rows)."""
    audit.record(action, **kw)
    tracing.annotate(action, decision=kw.get("decision"), reason=kw.get("reason"),
                     **{k: kw[k] for k in ("resource", "tables", "rows", "masked", "mode", "matched", "count") if k in kw})


@dataclass
class ToolCtx:
    run: Run
    role: EffectivePolicy
    user: dict
    tool_calls: int = 0


class Finding(BaseModel):
    id: str = Field(description="Short id such as F1, F2")
    source: str = Field(description="One of: usage, orders, tickets, calls, feedback, computed")
    statement: str = Field(description="One plain sentence stating the finding")
    value: float | None = Field(default=None, description="The key number in the statement, if any")
    query_id: str = Field(default="", description="The result id (Q, C, P, U, T or V) that produced this finding. "
                                                    "Empty only for a finding that says something is missing or undefined.")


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
    rec = connectors.get(c.role.sql_connector_id) if c.role.sql_connector_id else None
    _rec("tool.get_schema", user=c.user, agent=True, resource=rec["name"] if rec else "", decision="allow", run=c.run.id)
    return schema_for_role(c.role, connectors.schema_of(rec) if rec else {})


@function_tool(strict_mode=False)
def run_sql(ctx: RunContextWrapper[ToolCtx], query: str, purpose: str) -> str:
    """Run one read-only SELECT against the product warehouse. Returns columns and rows plus a query id.

    Args:
        query: A single SELECT statement. Use plain table names, explicit columns, and standard SQL.
        purpose: One short sentence saying what this query is for.
    """
    return do_run_sql(ctx.context, query, purpose)


def do_run_sql(c: ToolCtx, query: str, purpose: str, limit: int = MODEL_ROWS, internal: bool = False) -> str:
    """The gateway path for SQL: policy, guard, masking, source call, audit. Also called directly by tests."""
    _guard_calls(c)
    run = c.run
    qid = run.next_id("Q")
    if not c.role.sql_allowed:
        run.queries[qid] = {"id": qid, "kind": "sql", "title": purpose, "input": query, "denied": True,
                            "error": "Your role cannot query the warehouse.", "columns": [], "rows": [],
                            "row_count": 0, "ms": 0, "numbers": []}
        run.emit("tool", name="run_sql", status="error", id=qid, label=f"Denied: {purpose}", detail="no access")
        _rec("tool.run_sql", user=c.user, agent=True, resource="warehouse", decision="deny",
                     run=run.id, reason="role has no warehouse access", query=query[:500])
        return json.dumps({"query_id": qid, "error": "Your role cannot query the warehouse."})
    rec = connectors.get(c.role.sql_connector_id)
    run.emit("tool", name="run_sql", status="running", id=qid, label=purpose)
    try:
        g = sqlguard.validate(
            query, connectors.dialect_of(rec), set(c.role.tables),
            {t: set(cols) for t, cols in c.role.denied_columns.items()}, max_rows=settings.sql_max_rows,
            masked_columns=c.role.masked_columns,
            qualify={t: sch for t, sch in c.role.schema_of.items() if sch != c.role.home_schema},
        )
        res = connectors.instance(rec).query(g.sql, settings.sql_max_rows, settings.sql_timeout_s, c.role.db_role)
    except sqlguard.SQLRejected as e:
        run.queries[qid] = {"id": qid, "kind": "sql", "title": purpose, "input": query, "error": str(e),
                            "columns": [], "rows": [], "row_count": 0, "ms": 0, "numbers": [], "denied": True}
        run.emit("tool", name="run_sql", status="error", id=qid, label=purpose, detail=str(e))
        _rec("tool.run_sql", user=c.user, agent=True, resource=rec["name"], decision="deny",
                     run=run.id, reason=str(e), query=query[:500])
        return json.dumps({"query_id": qid, "error": str(e)})
    except Exception as e:  # noqa: BLE001 - surfaced to the model so it can fix the query
        msg = str(e).splitlines()[0][:300]
        source_denied = "permission denied" in msg.lower() or "row-level security" in msg.lower()
        run.queries[qid] = {"id": qid, "kind": "sql", "title": purpose, "input": query, "error": msg,
                            "columns": [], "rows": [], "row_count": 0, "ms": 0, "numbers": [],
                            "denied": source_denied}
        run.emit("tool", name="run_sql", status="error", id=qid, label=purpose, detail=msg)
        _rec("tool.run_sql", user=c.user, agent=True, resource=rec["name"],
                     decision="deny" if source_denied else "info", run=run.id,
                     reason=("source denied: " if source_denied else "error: ") + msg, query=query[:500])
        return json.dumps({"query_id": qid, "error": f"Query failed: {msg}"})

    rows = redactor.obj(res["rows"])
    run.queries[qid] = {
        "id": qid, "kind": "sql", "title": purpose, "input": query, "columns": res["columns"],
        "rows": rows[:50], "row_count": len(rows), "truncated": res["truncated"], "ms": res["ms"],
        "numbers": _numbers(rows), "tables": sorted(g.tables), "internal": internal,
    }
    run.emit("tool", name="run_sql", status="done", id=qid, label=purpose, rows=len(rows), ms=res["ms"])
    _rec("tool.run_sql", user=c.user, agent=True, resource=rec["name"], decision="allow", run=run.id,
                 tables=sorted(g.tables), rows=len(rows), masked=sorted(
                     f"{t}.{col}" for t in g.tables for col in c.role.masked_columns.get(t, {})))
    return json.dumps({"query_id": qid, "columns": res["columns"], "rows": rows[:limit],
                       "row_count": len(rows), "truncated": res["truncated"]}, default=str)


@function_tool(strict_mode=False)
def search_call_notes(ctx: RunContextWrapper[ToolCtx], keywords: list[str], limit: int = 5) -> str:
    """Search Sales and CS call notes (Granola) for keywords. Returns redacted excerpts and a call id.

    Args:
        keywords: Words or short phrases to look for, for example ["shipping", "checkout"].
        limit: Maximum notes to return (1 to 8).
    """
    return do_search_call_notes(ctx.context, keywords, limit)


def do_search_call_notes(c: ToolCtx, keywords: list[str], limit: int = 5) -> str:
    _guard_calls(c)
    run = c.run
    cid = run.next_id("C")
    label = "Search call notes: " + ", ".join(keywords)[:60]
    if not c.role.calls_allowed:
        run.queries[cid] = {"id": cid, "kind": "calls", "title": label, "input": ", ".join(keywords), "denied": True,
                            "error": "Your role cannot read call notes.", "columns": [], "rows": [], "row_count": 0,
                            "ms": 0, "numbers": []}
        run.emit("tool", name="search_call_notes", status="error", id=cid, label="Denied: call notes", detail="no access")
        _rec("tool.search_call_notes", user=c.user, agent=True, resource="calls", decision="deny",
                     run=run.id, reason="role has no call-notes access")
        return json.dumps({"call_id": cid, "error": "Your role cannot read call notes."})
    crec = connectors.get(c.role.calls_connector_id)
    run.emit("tool", name="search_call_notes", status="running", id=cid, label=label)
    try:
        res = connectors.instance(crec).search_notes(keywords, limit)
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
    _rec("tool.search_call_notes", user=c.user, agent=True, resource=crec["name"], decision="allow",
                 run=run.id, keywords=keywords[:8], matched=res["notes_matched"], mode=res["mode"])
    return json.dumps({"call_id": cid, "notes_scanned": res["notes_scanned"], "notes_matched": res["notes_matched"],
                       "results": res["results"]}, default=str)


# ---------------------------------------------------------------- OAuth sources
def _denied(c: ToolCtx, tool: str, qid: str, kind: str, label: str, what: str) -> str:
    msg = f"Your role cannot read {what}, or no connector for it is ready."
    c.run.queries[qid] = {"id": qid, "kind": kind, "title": label, "input": "", "denied": True, "error": msg,
                          "columns": [], "rows": [], "row_count": 0, "ms": 0, "numbers": []}
    c.run.emit("tool", name=tool, status="error", id=qid, label=f"Denied: {label}", detail="no access")
    _rec(f"tool.{tool}", user=c.user, agent=True, resource=what, decision="deny", run=c.run.id, reason="no access")
    return json.dumps({"query_id": qid, "error": msg})


def _source(c: ToolCtx, category: str):
    cid = c.role.app_sources.get(category)
    rec = connectors.get(cid) if cid else None
    return (rec, connectors.instance(rec)) if rec else (None, None)


def _failed(c: ToolCtx, tool: str, qid: str, kind: str, label: str, given: str, e: Exception, rec: dict) -> str:
    msg = redactor.text(str(e).splitlines()[0] if str(e) else type(e).__name__)[:300]
    c.run.queries[qid] = {"id": qid, "kind": kind, "title": label, "input": given, "error": msg, "columns": [],
                          "rows": [], "row_count": 0, "ms": 0, "numbers": []}
    c.run.emit("tool", name=tool, status="error", id=qid, label=label, detail=msg)
    _rec(f"tool.{tool}", user=c.user, agent=True, resource=rec["name"], decision="info", run=c.run.id, reason="error: " + msg)
    return json.dumps({"query_id": qid, "error": msg})


def _done(c: ToolCtx, tool: str, qid: str, kind: str, label: str, given: str, columns: list, rows: list,
          numbers: list[float], rec: dict, started: float, internal: bool) -> None:
    ms = int((time.monotonic() - started) * 1000)
    c.run.queries[qid] = {"id": qid, "kind": kind, "title": label, "input": given, "columns": columns, "rows": rows[:50],
                          "row_count": len(rows), "ms": ms, "numbers": numbers, "internal": internal}
    c.run.emit("tool", name=tool, status="done", id=qid, label=label, rows=len(rows), ms=ms)
    _rec(f"tool.{tool}", user=c.user, agent=True, resource=rec["name"], decision="allow", run=c.run.id, rows=len(rows))


def do_list_usage_tools(c: ToolCtx) -> str:
    _guard_calls(c)
    rec, conn = _source(c, "clickstream")
    if not rec:
        return json.dumps({"error": "No product analytics source is available to you."})
    try:
        tools = conn.read_tools()
    except Exception as e:  # noqa: BLE001
        return json.dumps({"error": redactor.text(str(e))[:300]})
    _rec("tool.list_usage_tools", user=c.user, agent=True, resource=rec["name"], decision="allow", run=c.run.id,
         count=len(tools))
    c.run.emit("tool", name="list_usage_tools", status="done", label=f"Read the {conn.label} tool list")
    return json.dumps({"source": conn.label, "tools": tools})


def do_query_usage(c: ToolCtx, tool: str, arguments: dict | None, purpose: str, internal: bool = False) -> str:
    _guard_calls(c)
    qid = c.run.next_id("U")
    rec, conn = _source(c, "clickstream")
    if not rec:
        return _denied(c, "query_usage", qid, "usage", purpose, "product analytics")
    given = f"{tool} {json.dumps(arguments or {}, default=str)[:600]}"
    c.run.emit("tool", name="query_usage", status="running", id=qid, label=purpose)
    started = time.monotonic()
    try:
        text = redactor.text(conn.call_tool(tool, dict(arguments or {}))["text"])
    except Exception as e:  # noqa: BLE001
        return _failed(c, "query_usage", qid, "usage", purpose, given, e, rec)
    _done(c, "query_usage", qid, "usage", purpose, given, ["result"], [[text[:4000]]], _text_numbers(text), rec,
          started, internal)
    return json.dumps({"query_id": qid, "result": text[:USAGE_OUTPUT], "truncated": len(text) > USAGE_OUTPUT})


def _text_numbers(text: str) -> list[float]:
    """Numbers a claim may cite. From JSON, only real values; from other text, anything that looks like one."""
    try:
        parsed = json.loads(text)
    except ValueError:
        return [float(x) for x in NUM_RE.findall(text)][:500]
    out: list[float] = []

    def walk(v):
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            out.append(float(v))
        elif isinstance(v, dict):
            for x in v.values():
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)
    walk(parsed)
    return out[:500]


def do_search_tickets(c: ToolCtx, keywords: list[str], since: str | None = None, limit: int = 8,
                      internal: bool = False) -> str:
    _guard_calls(c)
    qid = c.run.next_id("T")
    label = "Search tickets: " + ", ".join(keywords)[:60]
    rec, conn = _source(c, "support")
    if not rec:
        return _denied(c, "search_support_tickets", qid, "tickets", label, "support tickets")
    given = ", ".join(keywords) + (f" since {since}" if since else "")
    c.run.emit("tool", name="search_support_tickets", status="running", id=qid, label=label)
    started = time.monotonic()
    try:
        res = conn.search_tickets(keywords, since, max(1, min(int(limit), 20)))
    except Exception as e:  # noqa: BLE001
        return _failed(c, "search_support_tickets", qid, "tickets", label, given, e, rec)
    results = redactor.obj(res["results"])
    rows = [[t.get(f) for f in res["fields"]] for t in results]
    counts = res["matched_by_keyword"]
    _done(c, "search_support_tickets", qid, "tickets", label, given, res["fields"], rows,
          [float(n) for n in counts.values()] + [float(len(results))], rec, started, internal)
    return json.dumps({"query_id": qid, "matched_by_keyword": counts, "returned": len(results), "results": results},
                      default=str)


def do_search_feedback(c: ToolCtx, keywords: list[str], limit: int = 8, internal: bool = False) -> str:
    _guard_calls(c)
    qid = c.run.next_id("V")
    label = "Search survey feedback: " + ", ".join(keywords)[:60]
    rec, conn = _source(c, "recordings")
    if not rec:
        return _denied(c, "search_survey_feedback", qid, "feedback", label, "survey feedback")
    given = ", ".join(keywords)
    c.run.emit("tool", name="search_survey_feedback", status="running", id=qid, label=label)
    started = time.monotonic()
    try:
        res = conn.search_feedback(keywords, max(1, min(int(limit), 20)))
    except Exception as e:  # noqa: BLE001
        return _failed(c, "search_survey_feedback", qid, "feedback", label, given, e, rec)
    results = redactor.obj(res["results"])
    rows = [[r["response_id"], r["survey"], r["created_at"], " | ".join(e["text"] for e in r["excerpts"])] for r in results]
    _done(c, "search_survey_feedback", qid, "feedback", label, given, ["response_id", "survey", "created_at", "excerpts"],
          rows, [float(res["responses_matched"]), float(res["responses_scanned"]), float(res["surveys_scanned"])],
          rec, started, internal)
    return json.dumps({"query_id": qid, "responses_matched": res["responses_matched"],
                       "responses_scanned": res["responses_scanned"], "results": results}, default=str)


@function_tool(strict_mode=False)
async def list_usage_tools(ctx: RunContextWrapper[ToolCtx]) -> str:
    """List the read-only tools of the connected product analytics source (Mixpanel or Amplitude),
    with the arguments each one takes."""
    return await asyncio.to_thread(do_list_usage_tools, ctx.context)


@function_tool(strict_mode=False)
async def query_usage(ctx: RunContextWrapper[ToolCtx], tool: str, arguments_json: str, purpose: str) -> str:
    """Call one read-only analytics tool. Use list_usage_tools first to learn the names and arguments.

    Args:
        tool: The tool name exactly as listed.
        arguments_json: The tool's arguments as a JSON object.
        purpose: One short sentence saying what this is for.
    """
    try:
        args = json.loads(arguments_json or "{}")
        if not isinstance(args, dict):
            raise ValueError
    except ValueError:
        return json.dumps({"error": "arguments_json must be a JSON object."})
    return await asyncio.to_thread(do_query_usage, ctx.context, tool, args, purpose)


@function_tool(strict_mode=False)
async def search_support_tickets(ctx: RunContextWrapper[ToolCtx], keywords: list[str], since: str = "",
                                 limit: int = 8) -> str:
    """Search Zendesk tickets. Each keyword is searched on its own and returns a match count.

    Args:
        keywords: Up to 5 words or short phrases.
        since: Only tickets created after this date, YYYY-MM-DD. Empty for all.
        limit: Tickets to return (1 to 20).
    """
    return await asyncio.to_thread(do_search_tickets, ctx.context, keywords, since or None, limit)


@function_tool(strict_mode=False)
async def search_survey_feedback(ctx: RunContextWrapper[ToolCtx], keywords: list[str], limit: int = 8) -> str:
    """Search Hotjar survey and feedback responses for keywords. Returns excerpts and counts.

    Args:
        keywords: Words or short phrases to look for.
        limit: Responses to return (1 to 20).
    """
    return await asyncio.to_thread(do_search_feedback, ctx.context, keywords, limit)


# ---------------------------------------------------------------- code mode
CODE_FUNCTIONS = {
    "query": "query(sql, purpose) -> {'query_id', 'columns', 'rows'}: one read-only SELECT on the warehouse",
    "usage": "usage(tool, arguments_dict, purpose) -> {'query_id', 'result'}: a read-only analytics tool",
    "tickets": "tickets(keywords, since=None, limit=8) -> {'query_id', 'matched_by_keyword', 'results'}",
    "feedback": "feedback(keywords, limit=8) -> {'query_id', 'responses_matched', 'responses_scanned', 'results'}",
}


def code_functions(c: ToolCtx, names: tuple[str, ...]) -> dict:
    """The gateway functions this user's script may call: only the sources their policy allows."""
    def unwrap(text: str) -> dict:
        out = json.loads(text)
        if out.get("error"):
            raise RuntimeError(f"{out.get('query_id', '')}: {out['error']}")
        return out

    def query(sql, purpose="Query from analysis code"):
        return unwrap(do_run_sql(c, sql, purpose, limit=settings.sql_max_rows, internal=True))

    def usage(tool, arguments=None, purpose="Analytics call from analysis code"):
        return unwrap(do_query_usage(c, tool, arguments or {}, purpose, internal=True))

    def tickets(keywords, since=None, limit=8):
        return unwrap(do_search_tickets(c, list(keywords), since, limit, internal=True))

    def feedback(keywords, limit=8):
        return unwrap(do_search_feedback(c, list(keywords), limit, internal=True))

    have = {"query": c.role.sql_allowed, "usage": "clickstream" in c.role.app_sources,
            "tickets": "support" in c.role.app_sources, "feedback": "recordings" in c.role.app_sources}
    fns = {"query": query, "usage": usage, "tickets": tickets, "feedback": feedback}
    traced = {}
    for name in names:
        if have[name]:
            def call(*a, _fn=fns[name], _name=name, **k):
                with tracing.tool_span({"query": "run_sql"}.get(_name, _name), {"args": [str(x)[:500] for x in a]}):
                    return _fn(*a, **k)
            traced[name] = call
    return traced


def do_run_code(c: ToolCtx, code: str, names: tuple[str, ...]) -> str:
    _guard_calls(c)
    run = c.run
    pid = run.next_id("P")
    run.emit("tool", name="run_code", status="running", id=pid, label="Analyse with code")
    used: list[str] = []
    fns = code_functions(c, names)

    def save(name, value):
        if len(run.saved) >= 40 or len(json.dumps(value, default=str)) > 8_000:
            raise ValueError("Saved values must be small summaries, at most 40 of them.")
        run.saved[str(name)[:60]] = value
        return True

    def tracked(fn):
        def call(*a, **k):
            out = fn(*a, **k)
            used.append(out.get("query_id", ""))
            return out
        return call
    res = sandbox.run_python(code, {}, tools={**{n: tracked(f) for n, f in fns.items()}, "save": save})
    out = res.get("stdout") or ""
    _rec("tool.run_code", user=c.user, agent=True, resource="sandbox", decision="allow" if res["ok"] else "info",
         run=run.id, python_id=pid, ok=res["ok"])
    run.queries[pid] = {"id": pid, "kind": "python", "title": "Analysis code", "input": code, "columns": ["stdout"],
                        "rows": [[out]], "row_count": 1, "ms": 0, "numbers": [float(x) for x in NUM_RE.findall(out)][:200],
                        "error": res.get("error"), "query_ids": used}
    run.emit("tool", name="run_code", status="done" if res["ok"] else "error", id=pid, label="Analyse with code",
             detail=res.get("error"))
    shown = redactor.text(out[:CODE_OUTPUT])
    # a smaller model can take silent output for missing data and report that there is none
    silent = {} if out.strip() or not res["ok"] else {
        "note": "The script printed nothing, so you have seen no results. That does not mean there is no data. "
                "Run it again and print() what you need."}
    return json.dumps({"python_id": pid, "ok": res["ok"], "stdout": shown, "truncated": len(out) > CODE_OUTPUT,
                       "error": redactor.text(res.get("error") or "") or None, "query_ids": used,
                       "saved": sorted(run.saved), **silent})


def make_run_code(names: tuple[str, ...]):
    """A run_code tool that offers only the functions this specialist needs."""
    listing = "\n".join(f"  {CODE_FUNCTIONS[n]}" for n in names)
    description = ("Run Python that reads data and summarises it. Rows stay inside your script: only what you print "
                   f"comes back, at most {CODE_OUTPUT} characters, so print aggregates.\nFunctions:\n{listing}\n"
                   "  save(name, value): keep a small summary for the sizing step.\n"
                   "A function raises an error when access is denied. math, statistics and json are available.")

    async def run_code(ctx: RunContextWrapper[ToolCtx], code: str) -> str:
        return await asyncio.to_thread(do_run_code, ctx.context, code, names)
    return function_tool(run_code, name_override="run_code", description_override=description, strict_mode=False)


@function_tool(strict_mode=False)
def run_python(ctx: RunContextWrapper[ToolCtx], code: str, inputs_json: str = "{}") -> str:
    """Run short Python for arithmetic (sizing, rates, ranges). Only math, statistics, json, and a few
    standard modules are allowed. Read inputs from the dict `data`; values that analysis code saved are in
    data["saved"]. Print results as JSON.

    Args:
        code: Python code. Use print() for output.
        inputs_json: JSON object with numbers from earlier results, available as `data`.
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
    res = sandbox.run_python(code, {**data, "saved": run.saved})
    _rec("tool.run_python", user=c.user, agent=True, resource="sandbox", decision="allow" if res["ok"] else "info",
         run=run.id, python_id=pid, ok=res["ok"])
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
    """Submit the evidence you found. Call this once when your task is done.

    Args:
        findings: Each finding states one fact, the key number, and the result id that produced it.
    """
    c = ctx.context          # not counted against the tool limit: evidence must never be lost to it
    added = []
    for f in findings:
        item = f.model_dump()
        item["id"] = c.run.next_id("F")
        added.append(item)
    c.run.findings = c.run.findings + added
    _rec("tool.submit_findings", user=c.user, agent=True, resource="run", decision="info", run=c.run.id, count=len(added))
    c.run.emit("tool", name="submit_findings", status="done", label=f"Submitted {len(added)} findings")
    return json.dumps({"ok": True, "count": len(added), "ids": [a["id"] for a in added]})
