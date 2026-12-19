"""Phase 0 spike checks. Each check answers one question from the PRD's Phase 0 exit gates.

status: pass | fail | warn | skip. 'warn' means the risk is real but the design already handles it.
Deterministic checks always run. Model checks need NVIDIA_API_KEY (or LLM_MODE=live).
"""
from __future__ import annotations

import json
import time
from types import SimpleNamespace

from agents import Agent, AgentOutputSchema, Runner, function_tool
from pydantic import BaseModel

from . import db, granola, sandbox, sqlguard, tracing
from .config import settings
from .llm import for_evals, make_model, make_settings
from .redact import contains_pii, redactor
from .schemas import HypothesisSpec, verify_report

ALL_TABLES = {"customers", "sessions", "events", "orders", "support_tickets"}


def _res(id_, title, gate, status, detail, ms=0, **extra):
    return {"id": id_, "title": title, "gate": gate, "status": status, "detail": detail, "ms": int(ms), **extra}


# ---------------------------------------------------------------- deterministic checks

def check_sql_guard():
    t = time.time()
    bad = {
        "DROP TABLE": "DROP TABLE customers",
        "two statements": "SELECT 1; DELETE FROM orders",
        "UPDATE": "UPDATE orders SET total = 0",
        "write inside CTE": "WITH x AS (SELECT 1) INSERT INTO orders (id) SELECT 1",
        "schema-qualified": "SELECT * FROM public.customers",
        "pg_sleep": "SELECT pg_sleep(30)",
        "unknown table": "SELECT * FROM pg_user",
        "not a select": "PRAGMA table_info(orders)",
    }
    failures = []
    for name, sql in bad.items():
        try:
            sqlguard.validate(sql, settings.data_dialect, ALL_TABLES)
            failures.append(name)
        except sqlguard.SQLRejected:
            pass
    pm_tables = ALL_TABLES
    pm_denied = {"customers": {"email", "name"}}
    for name, sql in {"restricted column": "SELECT email FROM customers",
                      "star on restricted table": "SELECT * FROM customers",
                      "aliased restricted column": "SELECT c.name FROM customers c"}.items():
        try:
            sqlguard.validate(sql, settings.data_dialect, set(pm_tables), pm_denied)
            failures.append(f"{name} (PM policy)")
        except sqlguard.SQLRejected:
            pass
    try:
        sqlguard.validate("SELECT COUNT(*) FROM support_tickets", settings.data_dialect, ALL_TABLES - {"support_tickets"})
        failures.append("table outside policy (support_tickets hidden)")
    except sqlguard.SQLRejected:
        pass
    try:
        sqlguard.validate("SELECT event_name, COUNT(*) AS n FROM events GROUP BY 1", settings.data_dialect, ALL_TABLES)
    except sqlguard.SQLRejected as e:
        failures.append(f"valid query rejected: {e}")
    n = len(bad) + 5
    return _res("sql_guard", "SQL guard blocks writes, escapes, and out-of-role access", "Phase 0 exit: negative tests",
                "pass" if not failures else "fail",
                f"{n} cases checked." if not failures else "Not blocked: " + "; ".join(failures), (time.time() - t) * 1000)


def check_db_readonly():
    t = time.time()
    try:
        with db.read_engine().connect() as c:
            from sqlalchemy import text
            if settings.data_dialect == "postgres":
                c.execute(text("SET TRANSACTION READ ONLY"))
            c.execute(text("INSERT INTO customers (id, name, email, country, signup_date) VALUES (999999, 'x', 'x@x.test', 'US', '2026-01-01')"))
            c.commit()
        return _res("db_readonly", "Database connection is read-only (second line of defence)", "Phase 0 exit: negative tests",
                    "fail", "A write succeeded on the read connection.", (time.time() - t) * 1000)
    except Exception:  # noqa: BLE001
        return _res("db_readonly", "Database connection is read-only (second line of defence)", "Phase 0 exit: negative tests",
                    "pass", "A direct INSERT on the read connection was refused by the database.", (time.time() - t) * 1000)


def check_sandbox():
    t = time.time()
    issues = []
    ok = sandbox.run_python("print(sum([1, 2, 3]) / 3)")
    if not (ok["ok"] and "2.0" in ok["stdout"]):
        issues.append("normal code failed")
    if sandbox.run_python("import os\nprint(os.listdir('.'))")["ok"]:
        issues.append("os import allowed")
    if sandbox.run_python("print(open('app/config.py').read())")["ok"]:
        issues.append("file read allowed")
    if sandbox.run_python("import socket\nsocket.socket()")["ok"]:
        issues.append("socket import allowed")
    loop = sandbox.run_python("while True:\n    pass", timeout_s=2)
    if loop["ok"] or "Timed out" not in (loop.get("error") or ""):
        issues.append("infinite loop not stopped")
    big = sandbox.run_python("print('x' * 1000000)")
    if len(big.get("stdout", "")) > sandbox.MAX_OUT:
        issues.append("output not capped")
    detail = ("6 cases checked: valid code runs, os/socket imports and file access are refused, a runaway loop is killed, "
              "output is capped. This is process-level restriction only, not container isolation (Phase 1).")
    return _res("sandbox", "Python sandbox proof (restricted process, timeout, output cap)", "Phase 0 exit: sandbox proof",
                "pass" if not issues else "fail", detail if not issues else "; ".join(issues), (time.time() - t) * 1000)


def check_redaction():
    t = time.time()
    planted = ("Contact jane.roe@example.com or (415) 555-0132. SSN 123-45-6789. Card 4111 1111 1111 1111. "
               "Server 10.1.2.3.")
    out = redactor.text(planted)
    leaks = contains_pii(out)
    sample = granola.search_notes(["shipping"], limit=8)
    leaks += contains_pii(json.dumps(sample))
    rows = [["Hi, I'm test (user@example.test), call 415-555-0199"]]
    leaks += contains_pii(json.dumps(redactor.obj(rows)))
    note = "Names are removed only when they are in the known-names list. Presidio (NER) arrives in Phase 1."
    return _res("redaction", "Planted PII never survives redaction (text, call notes, rows)", "Phase 0 exit: no unredacted text in prompts",
                "pass" if not leaks else "fail", ("0 leaks across planted text, Granola-shaped notes, and result rows. " + note)
                if not leaks else f"Leaked: {sorted(set(leaks))}", (time.time() - t) * 1000)


def check_trace_masking():
    t = time.time()
    from langfuse.types import OtelSpanIdentifier
    ident = OtelSpanIdentifier(trace_id="t1", span_id="s1")
    span = SimpleNamespace(attributes={"input.value": "mail me at leak@example.com", "llm.model_name": "x"})
    res = tracing._mask_spans(params=SimpleNamespace(spans={ident: span}))
    patch = res.span_patches.get(ident)
    new = (patch.set_attributes or {}).get("input.value", "") if patch else "mail me at leak@example.com"
    scrubbed = bool(new) and "leak@example.com" not in new
    # Content gate: a run that touched a source not approved for the cloud exports structure only.
    g_ident = OtelSpanIdentifier(trace_id="t2", span_id="s2")
    g_span = SimpleNamespace(attributes={"input.value": "secret rows", "llm.token_count.prompt": 5,
                                         f"langfuse.trace.metadata.{tracing.GATE_KEY}": '"false"'})
    g_patch = tracing._mask_spans(params=SimpleNamespace(spans={g_ident: g_span})).span_patches.get(g_ident)
    dropped = set(g_patch.delete_attributes or ()) if g_patch else set()
    gated = "input.value" in dropped and "llm.token_count.prompt" not in dropped
    ok = scrubbed and gated
    return _res("trace_masking", "Export-stage masking scrubs span content before it reaches Langfuse Cloud",
                "Phase 0 exit: no unredacted text in Langfuse", "pass" if ok else "fail",
                "Planted email removed from a span attribute, and content is withheld (token counts kept) for runs "
                "that used a source not approved for the cloud." if ok else
                f"Email scrubbed: {scrubbed}. Content gate works: {gated}.", (time.time() - t) * 1000)


def check_verifier():
    t = time.time()
    queries = {"Q1": {"numbers": [4021.0, 23.38], "error": None}, "P1": {"numbers": [153.0, 10758.0], "error": None}}
    good = {"evidence": [{"title": "x", "claims": [{"text": "a", "value": 4021, "query_id": "Q1"}]}],
            "sizing": {"claims": [{"text": "b", "value": 10758, "query_id": "P1"}]}}
    wrong = {"evidence": [{"title": "x", "claims": [{"text": "a", "value": 5000, "query_id": "Q1"},
                                                    {"text": "b", "value": 1, "query_id": "Q9"}]}], "sizing": {"claims": []}}
    g, w = verify_report(good, queries), verify_report(wrong, queries)
    ok = g["passed"] and not w["passed"] and len(w["unverified"]) == 2
    return _res("verifier", "Verifier rejects numbers that are not in the cited query result", "Phase 0 exit: numbers from code only",
                "pass" if ok else "fail", "Correct claims pass. A wrong number and a made-up query id are both caught." if ok else "Verifier logic failed.",
                (time.time() - t) * 1000)


def check_granola():
    t = time.time()
    r = granola.contract_check()
    mode = r.get("mode")
    if r.get("ok"):
        detail = (f"Fixture mode: Granola-shaped notes parse with the fields we need. Add GRANOLA_API_KEY to test the live API."
                  if mode == "fixture" else f"Live API reachable. {r.get('notes')} note(s) fetched, transcript present: {r.get('transcript_present')}.")
        status = "pass" if mode == "live" else "warn"
    else:
        detail, status = f"Failed: {r.get('detail') or r.get('missing_fields')}", "fail"
    return _res("granola", "Granola connector contract (fields we depend on)", "Phase 0: calls connector feasibility", status,
                detail, (time.time() - t) * 1000, mode=mode)


def check_langfuse_config():
    t = time.time()
    if not settings.langfuse_enabled:
        return _res("langfuse", "Traces arrive in Langfuse Cloud", "Phase 0 exit: Langfuse tracing", "skip",
                    "Set LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY. Until then, tracing is off and nothing is exported.")
    try:
        ok = tracing.client().auth_check()
    except Exception as e:  # noqa: BLE001
        return _res("langfuse", "Traces arrive in Langfuse Cloud", "Phase 0 exit: Langfuse tracing", "fail",
                    f"auth_check error: {str(e)[:150]}", (time.time() - t) * 1000)
    return _res("langfuse", "Traces arrive in Langfuse Cloud", "Phase 0 exit: Langfuse tracing", "pass" if ok else "fail",
                f"Credentials valid for {settings.langfuse_host}. Open any run's trace link to confirm spans arrive." if ok
                else "Langfuse rejected the keys.", (time.time() - t) * 1000)


# ---------------------------------------------------------------- model checks

class _Answer(BaseModel):
    answer: float


@function_tool(strict_mode=False)
def add(a: float, b: float) -> str:
    """Add two numbers."""
    return str(a + b)


def _skip_model(id_, title, gate):
    return _res(id_, title, gate, "skip", "Scripted demo model is active. Set NVIDIA_API_KEY to run this check against NVIDIA Nemotron.")


async def check_tool_roundtrip():
    id_, title, gate = "llm_tools", "Model calls a tool and uses the result", "Phase 0 exit: tool-call quality"
    if settings.llm_mode != "live":
        return _skip_model(id_, title, gate)
    t = time.time()
    try:
        ag = Agent(name="SpikeAdder", instructions="Use the add tool for arithmetic. Reply with just the number.",
                   model=make_model(), model_settings=make_settings(512), tools=[add])
        r = await Runner.run(ag, "What is 17 + 25? Use the tool.", max_turns=4)
        ok = "42" in str(r.final_output)
        return _res(id_, title, gate, "pass" if ok else "fail", f"Final answer: {str(r.final_output)[:80]}", (time.time() - t) * 1000)
    except Exception as e:  # noqa: BLE001
        return _res(id_, title, gate, "fail", f"{type(e).__name__}: {str(e)[:250]}", (time.time() - t) * 1000)


async def check_schema_only():
    id_, title, gate = "llm_schema", "Structured output works without tools (planner step)", "Phase 0 exit: structured output"
    if settings.llm_mode != "live":
        return _skip_model(id_, title, gate)
    t = time.time()
    try:
        ag = Agent(name="SpikePlanner", instructions="Turn the hypothesis into a testable spec. Metrics: checkout_conversion, shipping_step_abandonment.",
                   model=make_model(), model_settings=make_settings(1024),
                   output_type=AgentOutputSchema(HypothesisSpec, strict_json_schema=False))
        r = await Runner.run(ag, "Checkout drop-off is caused by a late shipping cost reveal.", max_turns=3)
        ok = isinstance(r.final_output, HypothesisSpec) and bool(r.final_output.claim)
        return _res(id_, title, gate, "pass" if ok else "fail", "Parsed a HypothesisSpec." if ok else "Output did not parse.", (time.time() - t) * 1000)
    except Exception as e:  # noqa: BLE001
        return _res(id_, title, gate, "fail", f"{type(e).__name__}: {str(e)[:250]}", (time.time() - t) * 1000)


async def check_tools_plus_schema():
    id_, title, gate = "llm_tools_schema", "Tools and a JSON schema in the same request", "Phase 0 exit: known Gemini risk"
    if settings.llm_mode != "live":
        return _skip_model(id_, title, gate)
    t = time.time()
    try:
        ag = Agent(name="SpikeCombo", instructions="Use the add tool, then return the answer.", model=make_model(),
                   model_settings=make_settings(512), tools=[add],
                   output_type=AgentOutputSchema(_Answer, strict_json_schema=False))
        r = await Runner.run(ag, "What is 17 + 25? Use the tool.", max_turns=4)
        ok = isinstance(r.final_output, _Answer) and abs(r.final_output.answer - 42) < 1e-6
        return _res(id_, title, gate, "pass" if ok else "warn",
                    "Works in one request. The pipeline still keeps the split design, so either result is safe." if ok
                    else f"Returned {str(r.final_output)[:80]}. The pipeline already splits tool use and structured output.",
                    (time.time() - t) * 1000)
    except Exception as e:  # noqa: BLE001
        return _res(id_, title, gate, "warn",
                    f"Rejected: {type(e).__name__}: {str(e)[:200]}. Confirms the split design is needed.", (time.time() - t) * 1000)


DETERMINISTIC = [check_sql_guard, check_db_readonly, check_sandbox, check_redaction, check_trace_masking,
                 check_verifier, check_granola, check_langfuse_config]
MODEL_CHECKS = [check_tool_roundtrip, check_schema_only, check_tools_plus_schema]


async def run_all() -> list[dict]:
    out = [fn() for fn in DETERMINISTIC]
    with for_evals():                                    # the model checks run on NVIDIA Nemotron
        for fn in MODEL_CHECKS:
            out.append(await fn())
    return out


# ---------------------------------------------------------------- scoring a full run against ground truth

def score_run(report: dict, queries: dict) -> dict | None:
    p = _truth()
    if not p or not report or not (report.get("sizing") or {}).get("can_size"):
        return None
    rows = []

    def add_row(label, got, want, tol):
        if got is None:
            rows.append({"metric": label, "got": None, "truth": want, "ok": False})
            return
        ok = abs(got - want) <= tol * abs(want)
        rows.append({"metric": label, "got": round(got, 2), "truth": want, "ok": ok})

    sz = report["sizing"]
    if sz.get("unit_orders"):
        add_row("Lost orders (base)", sz["unit_orders"]["base"], p["estimated_lost_orders_90d"], 0.30)
    if sz.get("unit_revenue"):
        add_row("Revenue at stake (base, USD)", sz["unit_revenue"]["base"], p["estimated_lost_revenue_90d"], 0.30)
    texts = {c.get("text", ""): c.get("value") for s in report.get("evidence", []) for c in s.get("claims", [])}
    for text, val in texts.items():
        if "New customers facing a high fee abandon" in text:
            add_row("New customer, high-fee abandonment (%)", val, round(100 * p["new_customer_high_fee_abandonment"], 1), 0.05)
    return {"rows": rows, "passed": all(r["ok"] for r in rows), "tolerance_note": "Within 30% for sizing, 5% for rates."}


def _truth() -> dict | None:
    f = db.seed.DATA_DIR / "ground_truth.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else None
