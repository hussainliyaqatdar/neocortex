"""The analyst pipeline, built on the OpenAI Agents SDK.

Planner (typed output) -> Lead analyst, which calls specialists as tools (transactions, usage, support, calls,
sizing; each with only its own tools, FR-A2 and FR-A4) -> Writer (typed output) -> deterministic verifier.
Specialists read data in code mode (FR-A5), so rows stay in the sandbox. Tool-using and schema-producing steps are
kept separate on purpose,
because some OpenAI-compatible endpoints reject a request that has both tools and a JSON schema.
The spike check "tools + schema together" measures whether that split is needed on Gemini 3.8 Flash.
"""
from __future__ import annotations

import asyncio
import json
import time

from agents import Agent, AgentOutputSchema, RunContextWrapper, RunHooks, Runner, function_tool
from agents.exceptions import MaxTurnsExceeded

from . import audit, connectors, prompts, scorers, tenancy, tracing
from .config import settings
from . import knowledge
from .llm import make_model, make_settings, model_name
from .policy import SOURCE_NAMES, effective
from .redact import redactor
from .runs import Run, store
from .schemas import HypothesisSpec, Report, verify_report
from .tools import (ToolCtx, get_schema, list_usage_tools, make_run_code, query_usage, run_python, search_call_notes,
                    search_support_tickets, search_survey_feedback, submit_findings)

DEMO_WINDOW = "\nData window: 2026-09-01 to 2026-11-29. Currency: USD."


class Hooks(RunHooks):
    async def on_agent_start(self, context, agent):
        context.context.run.emit("agent", name=agent.name, status="start")

    async def on_agent_end(self, context, agent, output):
        context.context.run.emit("agent", name=agent.name, status="done")


def _add_usage(run: Run, result) -> None:
    try:
        u = result.context_wrapper.usage
        run.usage["requests"] += int(u.requests)
        run.usage["input_tokens"] += int(u.input_tokens)
        run.usage["output_tokens"] += int(u.output_tokens)
    except Exception:  # noqa: BLE001
        pass


def _evidence_digest(run: Run) -> list[dict]:
    out = []
    for q in run.queries.values():
        if q.get("error"):
            out.append({"id": q["id"], "kind": q["kind"], "title": q["title"], "error": q["error"]})
            continue
        item = {"id": q["id"], "kind": q["kind"], "title": q["title"], "columns": q["columns"],
                "row_count": q["row_count"]}
        if not q.get("internal"):          # rows read inside code mode stay out of every prompt
            item["rows"] = q["rows"][:25]
        out.append(item)
    return out


def prompts_label(versions: dict) -> str:
    """Which edited prompts a run used, for traces and the internal panel."""
    return ", ".join(f"{k} v{v}" for k, v in sorted(versions.items())) or "built-in"


def access_gaps(run: Run, role) -> list[str]:
    gaps = []
    if not role.sql_allowed:
        gaps.append("Warehouse data: no access for your role.")
    elif "support_tickets" in knowledge.documented_tables(role.sql_connector_id) and "support_tickets" not in role.tables:
        gaps.append("Support tickets: no access for your role.")
    if not role.calls_allowed and connectors.primary("calls", only_usable=False):     # no call-notes source connected: nothing to be missing
        gaps.append("Sales and CS call notes (Granola): no access for your role.")
    for t, cols in role.denied_columns.items():
        if t in knowledge.documented_tables(role.sql_connector_id) or t in role.tables:
            gaps.append(f"Restricted columns hidden from you: {t}.{', '.join(sorted(cols))}.")
    for t, cols in role.masked_columns.items():
        gaps.append(f"Masked columns (hashed or masked for you): {t}.{', '.join(sorted(cols))}.")
    for category, label in SOURCE_NAMES.items():
        if (connectors.primary(category, only_usable=False) and category not in role.app_sources
                and not any(n.startswith(label) for n in role.notes)):
            gaps.append(f"{label}: no access for your role.")
    gaps.extend(role.notes)
    return gaps


HIDDEN_COLUMN_GAPS = ("Restricted columns", "Masked columns")   # normal for most roles, not a missing source


def apply_guards(report: dict, gaps: list[str]) -> dict:
    """Two rules the writer does not get to break, whatever it returns."""
    if report["confidence"] == "High" and any(not g.startswith(HIDDEN_COLUMN_GAPS) for g in gaps):
        report["confidence"] = "Medium"
        report["confidence_reasons"] = [*report["confidence_reasons"], "Lowered from High: a data source was not available."]
    if report["verdict"] in ("Inconclusive", "Not supported", "Answered", "Cannot answer") and report["sizing"]["can_size"]:
        report["sizing"] = {"can_size": False, "unit_orders": None, "unit_revenue": None, "formula": "",
                            "assumptions": [], "claims": [],
                            "reason": "Not sized: the data does not show that this cause is behind the problem."
                            if report["verdict"] in ("Inconclusive", "Not supported")
                            else "Not sized: sizing applies to a hypothesis about a problem, not to a question."}
    return report


def _specialist(tool_name: str, title: str, description: str, instructions: str, tools: list, model, ms):
    """One specialist wrapped as a tool for the lead analyst. It gets the hypothesis and its task, nothing else."""
    agent = Agent(name=title, model=model, model_settings=ms, instructions=instructions, tools=tools)

    async def run_specialist(ctx: RunContextWrapper[ToolCtx], task: str) -> str:
        c = ctx.context
        before = len(c.run.findings)
        label = "Question" if (c.run.spec or {}).get("kind") == "question" else "Hypothesis"
        payload = f"Task: {task}\n\n{label}: {c.run.hypothesis}\n\nSpec:\n{json.dumps(c.run.spec)}"
        if tool_name == "sizing_agent":
            # a short preview of each saved summary, so the script can be written without guessing its shape
            saved = "\n".join(f"  {k}: {redactor.text(json.dumps(v, default=str))[:500]}" for k, v in c.run.saved.items())
            payload += (f"\n\nFindings so far:\n{json.dumps(c.run.findings)}"
                        f"\n\nSaved values (data[\"saved\"]):\n{saved or '  none'}")
        try:
            result = await Runner.run(agent, payload, context=c, max_turns=settings.specialist_max_turns, hooks=Hooks())
        except MaxTurnsExceeded:
            return json.dumps({"specialist": title, "error": "ran out of steps", "findings": c.run.findings[before:]})
        _add_usage(c.run, result)
        return json.dumps({"specialist": title, "summary": str(result.final_output)[:600],
                           "findings": c.run.findings[before:]})
    return function_tool(run_specialist, name_override=tool_name, description_override=description, strict_mode=False)


def specialists(role, model, ms, dialect: str, snap: prompts.Snapshot | None = None) -> list:
    """The specialists this user's policy gives something to read, each with only the tools it needs."""
    snap = snap or prompts.Snapshot({})            # built-in text
    code = snap.text("code_rules", dialect=dialect)
    rules = snap.text("specialist_rules")
    apps = role.app_sources
    out = []
    if role.sql_allowed:
        out.append(_specialist(
            "data_analyst", "Data analyst",
            "General questions about the warehouse data: counts, rates, cohorts, funnels, retention, churn, revenue and "
            "marketing. Applies the approved metric definitions and reports when data, a definition or a relationship is missing.",
            snap.text("analyst") + rules + code,
            [get_schema, make_run_code(("query",)), submit_findings], model, ms))
        out.append(_specialist(
            "transactions_specialist", "Transactions", "Orders, order value, cancellations and customers.",
            snap.text("transactions") + rules + code,
            [get_schema, make_run_code(("query",)), submit_findings], model, ms))
    if role.sql_allowed or "clickstream" in apps:
        names = ((("query",) if role.sql_allowed else ()) + (("usage",) if "clickstream" in apps else ()))
        extra = ("\n- A product analytics source is connected. Call list_usage_tools to see its tools, then query_usage."
                 if "clickstream" in apps else "")
        tools = [get_schema] if role.sql_allowed else []
        tools += [make_run_code(names)] + ([list_usage_tools, query_usage] if "clickstream" in apps else [])
        out.append(_specialist(
            "usage_specialist", "Usage", "Product behaviour: funnels, drop-off and segments.",
            snap.text("usage") + rules + (code if role.sql_allowed else "") + extra,
            tools + [submit_findings], model, ms))
    warehouse_tickets = role.sql_allowed and "support_tickets" in role.tables
    if warehouse_tickets or "support" in apps or "recordings" in apps:
        names = ((("query",) if warehouse_tickets else ()) + (("tickets",) if "support" in apps else ())
                 + (("feedback",) if "recordings" in apps else ()))
        tools = [get_schema] if warehouse_tickets else []
        tools += [make_run_code(names)]
        tools += [search_support_tickets] if "support" in apps else []
        tools += [search_survey_feedback] if "recordings" in apps else []
        out.append(_specialist(
            "support_specialist", "Support and feedback", "Support tickets and survey responses.",
            snap.text("support") + rules + (code if warehouse_tickets else ""),
            tools + [submit_findings], model, ms))
    if role.calls_allowed:
        out.append(_specialist(
            "calls_specialist", "Calls", "Sales and customer success call notes.",
            snap.text("calls") + rules, [search_call_notes, submit_findings], model, ms))
    if out:
        out.append(_specialist(
            "sizing_agent", "Sizing", "Estimate the size of the opportunity from the evidence. Call last.",
            snap.text("sizing") + rules, [run_python, submit_findings], model, ms))
    return out


async def execute_run(run: Run, user: dict) -> None:
    # the analysis only ever sees its own organization's sources and metrics
    with tenancy.use(run.org_id or user.get("org_id") or tenancy.current()):
        await _analyse(run, user)


STOPPED = "Stopped by you."


async def _analyse(run: Run, user: dict) -> None:
    role = await asyncio.to_thread(effective, user, run.warehouse_id or None)
    ctx = ToolCtx(run=run, role=role, user=user)
    run.status = "running"
    run.llm_mode = settings.llm_mode
    run.model = model_name()
    t0 = time.time()
    run.emit("status", message="Run started", mode=run.llm_mode, model=run.model)
    model = make_model()
    ms = make_settings()
    hooks = Hooks()
    used = [connectors.get(cid) for cid in (role.sql_connector_id if role.sql_allowed else None,
                                            role.calls_connector_id if role.calls_allowed else None,
                                            *role.app_sources.values()) if cid]
    share = all(connectors.cloud_ok(r) for r in used)
    snap = await asyncio.to_thread(prompts.snapshot)
    warehouse = connectors.get(role.sql_connector_id) if role.sql_connector_id else None
    run.share_content, run.prompt_versions = share, snap.versions
    run.synthetic = bool(warehouse and warehouse["kind"] == "demo_warehouse")
    with tracing.run_trace(run.id, user["id"], run.hypothesis, run.llm_mode, model=run.model, role=role.key,
                           share_content=share, prompts_used=prompts_label(snap.versions),
                           tags=("ask", *run.trace_tags), extra=run.trace_meta) as th:
        run.trace_url = th.url
        try:
            async with asyncio.timeout(settings.run_timeout_s):
                # 1. Plan
                planner = Agent(
                    name="Planner", model=model, model_settings=ms,
                    instructions=snap.text("planner", metrics=", ".join(
                        m["name"] for m in knowledge.approved_metrics())) + (DEMO_WINDOW if run.synthetic else ""),
                    output_type=AgentOutputSchema(HypothesisSpec, strict_json_schema=False),
                )
                pr = await Runner.run(planner, run.hypothesis, context=ctx, max_turns=3, hooks=hooks)
                _add_usage(run, pr)
                spec: HypothesisSpec = pr.final_output
                run.spec = spec.model_dump()
                run.emit("spec", spec=run.spec)

                # 2. Gather evidence: the lead analyst calls specialists, which read data in code mode
                sql_rec = connectors.get(role.sql_connector_id) if role.sql_connector_id else None
                team = specialists(role, model, ms, connectors.dialect_of(sql_rec) if sql_rec else settings.data_dialect,
                                   snap)
                if not team:
                    raise RuntimeError("No data source is available to you. Ask an admin to connect one.")
                lead = Agent(name="Lead analyst", model=model, model_settings=ms, instructions=snap.text("lead"), tools=team)
                l_input = (f"{'Question' if spec.kind == 'question' else 'Hypothesis'}: {run.hypothesis}\n\nStructured spec:\n{json.dumps(run.spec)}\n\n"
                           f"Your role: {role.label}. Specialists available: {', '.join(t.name for t in team)}.")
                lr = await Runner.run(lead, l_input, context=ctx, max_turns=settings.max_turns, hooks=hooks)
                _add_usage(run, lr)
                if not run.findings:
                    run.emit("status", message="No findings yet. Asking the lead analyst once more.")
                    nudge = lr.to_input_list() + [{"role": "user", "content": "No findings were submitted. Call a specialist now."}]
                    lr = await Runner.run(lead, nudge, context=ctx, max_turns=6, hooks=hooks)
                    _add_usage(run, lr)
                if not run.findings:
                    if spec.kind != "question":
                        raise RuntimeError("The analysis finished without any findings.")
                    # a question that nothing could answer still gets an honest report, not an error
                    run.emit("status", message="No findings. Writing a report that says the question could not be answered.")

                # 3. Write the report, then verify every number
                gaps = access_gaps(run, role)
                writer = Agent(
                    name="Writer", model=model, model_settings=make_settings(6000),
                    instructions=snap.text("writer"),
                    output_type=AgentOutputSchema(Report, strict_json_schema=False),
                )
                w_payload = {"hypothesis": run.hypothesis, "spec": run.spec, "findings": run.findings,
                             "results": _evidence_digest(run), "access_gaps": gaps}
                wr = await Runner.run(writer, json.dumps(w_payload, default=str), context=ctx, max_turns=3, hooks=hooks)
                _add_usage(run, wr)
                report = apply_guards(wr.final_output.model_dump(), gaps)
                ver = verify_report(report, run.queries)
                if not ver["passed"] and ver["unverified"]:
                    run.emit("status", message=f"{len(ver['unverified'])} claim(s) failed verification. Asking the writer to fix them.")
                    fix = {"role": "user", "content": "These claims failed verification. Correct the number from the cited "
                           "result or remove the claim, then return the full report again:\n"
                           + json.dumps([{"text": b["text"], "value": b.get("value"), "query_id": b.get("query_id"),
                                          "problem": b["problem"]} for b in ver["unverified"]])}
                    wr2 = await Runner.run(writer, wr.to_input_list() + [fix], context=ctx, max_turns=3, hooks=hooks)
                    _add_usage(run, wr2)
                    report = apply_guards(wr2.final_output.model_dump(), gaps)
                    ver = verify_report(report, run.queries)
                report["access_gaps"] = gaps
                run.report, run.verification = report, ver
                run.emit("verify", passed=ver["passed"], verified=ver["verified"], total=ver["total_claims"])
                th.score("citation_coverage", ver["coverage"], f"{ver['verified']} of {ver['total_claims']} claims verified")
                th.score("verifier_passed", 1.0 if ver["passed"] else 0.0, boolean=True)
                for name, value in scorers.run_scores(report, run.queries, ver, role).items():
                    if name != "citation_coverage":
                        th.score(name, value, boolean=True)
                th.score("run_time_seconds", time.time() - t0)
                run.status = "done"
                th.finish({"verdict": report["verdict"], "confidence": report["confidence"], "headline": report["headline"],
                           "recommendation": report["recommendation_summary"]},
                          metadata={"claims_verified": ver["verified"], "claims_total": ver["total_claims"],
                                    "queries": len(run.queries), "model_requests": run.usage["requests"],
                                    "access_gaps": len(gaps)})
        except asyncio.CancelledError:
            # The person pressed Stop (this task only ends this way when that endpoint cancels it). It is not re-raised, so the
            # run is still saved and audited below. The page shows this text as "Stopped", not as a failure.
            run.status, run.error = "failed", STOPPED
        except TimeoutError:
            run.status = "failed"
            run.error = f"The analysis took longer than {settings.run_timeout_s // 60} minutes and was stopped. Run it again."
        except MaxTurnsExceeded:
            run.status, run.error = "failed", "The analyst ran out of steps before finishing. Try a narrower hypothesis."
        except Exception as e:  # noqa: BLE001
            run.status, run.error = "failed", redactor.text(f"{type(e).__name__}: {e}")[:500]
        finally:
            run.elapsed_s = round(time.time() - t0, 1)
            if run.status == "failed":
                run.emit("error", message=run.error)
                th.finish({"error": run.error}, error=run.error)
            run.emit("status", message="Finished" if run.status == "done" else "Failed", final=True)
    tracing.flush()
    store.persist(run)
    audit.record("run.finish", user=user, resource=run.id, decision="allow" if run.status == "done" else "info",
                 status=run.status, role=role.key, model=run.model, requests=run.usage["requests"],
                 verified=(run.verification or {}).get("verified"), claims=(run.verification or {}).get("total_claims"))
