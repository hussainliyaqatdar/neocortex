"""Tracing: what actually leaves the process. Uses an in-memory exporter, so no Langfuse account is needed."""
import pytest
from opentelemetry.sdk.trace.export import SimpleSpanProcessor  # noqa: F401
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app import tracing

LEAK = "reach me at leak.person@example.com"


@pytest.fixture(scope="module")
def exporter():
    exp = InMemorySpanExporter()
    tracing._ready, tracing._client = False, None
    tracing.setup(span_exporter=exp)
    assert tracing.enabled()
    yield exp
    tracing._client.shutdown()
    tracing._ready, tracing._client = False, None


def _spans(exp):
    tracing.flush()
    return list(exp.get_finished_spans())


def _run(share: bool, fail: bool = False):
    c = tracing.client()
    with tracing.run_trace("run-1", "user-uuid-1", f"Does shipping hurt retention? {LEAK}", "live",
                           model="gemini-3.8-flash", role="pm", share_content=share) as th:
        with c.start_as_current_observation(name="plan-hypothesis", as_type="generation", model="gemini-3.8-flash",
                                            input=[{"role": "user", "content": LEAK}], usage_details={"input": 12, "output": 5}) as g:
            g.update(output={"role": "assistant", "content": "ok " + LEAK})
        with c.start_as_current_observation(name="run_sql", as_type="tool", input={"query": "SELECT 1"}):
            tracing.annotate("tool.run_sql", decision="deny", reason="column blocked: customers.email", resource="warehouse")
        th.score("verifier_passed", 1.0, boolean=True)
        th.finish({"error": "boom"} if fail else {"verdict": "Supported"}, error="boom" if fail else None)
        return th


def _attrs(span):
    return dict(span.attributes or {})


def _all_text(spans):
    return " ".join(str(v) for s in spans for v in _attrs(s).values())


def test_trace_shape_and_attributes(exporter):
    exporter.clear()
    _run(share=True)
    spans = _spans(exporter)
    names = {s.name for s in spans}
    assert {"test-hypothesis", "plan-hypothesis", "run_sql"} <= names
    root = next(s for s in spans if s.name == "test-hypothesis")
    a = _attrs(root)
    assert a.get("langfuse.observation.type") == "chain"
    assert a.get("langfuse.trace.name") == "test-hypothesis"
    assert a.get("user.id") == "user-uuid-1"                      # pseudonymous id, never an email
    assert a.get("langfuse.environment") == "development"
    assert a.get("langfuse.release")
    assert "session.id" not in a                                  # one-run sessions only add noise
    assert "Supported" in str(a.get("langfuse.observation.output"))
    gen = next(s for s in spans if s.name == "plan-hypothesis")
    g = _attrs(gen)
    assert g.get("langfuse.observation.type") == "generation"
    assert g.get("langfuse.observation.model.name") == "gemini-3.8-flash"
    assert "langfuse.observation.usage_details" in g


def test_pii_is_redacted_everywhere(exporter):
    exporter.clear()
    _run(share=True)
    assert "leak.person@example.com" not in _all_text(_spans(exporter))


def test_tool_span_carries_the_gateway_decision(exporter):
    exporter.clear()
    _run(share=True)
    tool = next(s for s in _spans(exporter) if s.name == "run_sql")
    t = _attrs(tool)
    assert t.get("langfuse.observation.level") == "WARNING"
    assert "column blocked" in str(t.get("langfuse.observation.status_message"))
    gw = t.get("langfuse.observation.metadata.gateway", "")
    assert '"decision": "deny"' in gw and "warehouse" in gw
    assert t.get("langfuse.observation.type") == "tool"        # annotating must not downgrade the type


def test_failed_run_is_marked_error(exporter):
    exporter.clear()
    _run(share=True, fail=True)
    root = next(s for s in _spans(exporter) if s.name == "test-hypothesis")
    assert _attrs(root).get("langfuse.observation.level") == "ERROR"


def test_content_is_withheld_for_unapproved_sources(exporter):
    """If a run used a source that is not approved for the cloud, only structure is exported."""
    exporter.clear()
    _run(share=False)
    spans = _spans(exporter)
    text = _all_text(spans)
    assert "leak.person" not in text and "SELECT 1" not in text and "Supported" not in text
    # Structure survives: names, types, model, tokens, decisions.
    gen = next(s for s in spans if s.name == "plan-hypothesis")
    assert _attrs(gen).get("langfuse.observation.model.name") == "gemini-3.8-flash"
    assert "langfuse.observation.usage_details" in _attrs(gen)
    tool = next(s for s in spans if s.name == "run_sql")
    assert _attrs(tool).get("langfuse.observation.level") == "WARNING"


def test_annotate_is_safe_without_a_span_or_when_off():
    tracing.annotate("tool.run_sql", decision="allow", rows=3)   # no active span: must not raise
    c = tracing._client
    tracing._client = None
    try:
        tracing.annotate("tool.run_sql", decision="allow")
        with tracing.run_trace("r", "u", "h", "fake") as th:
            th.finish({"x": 1}, error="e")
            th.score("s", 1.0)
    finally:
        tracing._client = c


# ---------------------------------------------------------------------------------------------------------
# End to end: a real run through the real agents (scripted model), with spans captured in memory.

@pytest.fixture(scope="module")
def live_app(exporter):
    import socket
    import threading
    import time

    import uvicorn

    from app.config import settings
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    object.__setattr__(settings, "port", port)   # the scripted model calls back into this server
    srv = uvicorn.Server(uvicorn.Config("app.main:app", port=port, log_level="error"))
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    for _ in range(60):
        if srv.started:
            break
        time.sleep(0.25)
    yield f"http://127.0.0.1:{port}"
    srv.should_exit = True
    th.join(timeout=10)


def test_real_run_produces_one_well_formed_trace(exporter, live_app, monkeypatch):
    from app import fake_llm

    from .conftest import SAM, Api
    # Specialists are only offered sources the user can read, so force one refused call from inside code mode.
    blocked = 'try:\n    query("SELECT email FROM customers")\nexcept RuntimeError:\n    pass\n'
    monkeypatch.setattr(fake_llm, "USAGE_CODE", blocked + fake_llm.USAGE_CODE)
    exporter.clear()
    d = Api(live_app, SAM).run("Does slow shipping reduce retention?")
    assert d["status"] == "done", d.get("error")
    spans = _spans(exporter)
    assert len({s.context.trace_id for s in spans}) == 1, "a run must be exactly one trace"
    root = next(s for s in spans if s.name == tracing.TRACE_NAME)
    # Every other span descends from the run's root, so nothing dangles at the top of the trace.
    by_id = {s.context.span_id: s for s in spans}

    def top(s):
        while s.parent is not None and s.parent.span_id in by_id:
            s = by_id[s.parent.span_id]
        return s
    assert all(top(s).context.span_id == root.context.span_id for s in spans)
    kinds = {}
    for s in spans:
        a = _attrs(s)
        k = a.get("langfuse.observation.type") or a.get("openinference.span.kind")
        kinds.setdefault(str(k).upper(), []).append(s)
    assert {"LLM", "TOOL", "AGENT"} <= set(kinds), set(kinds)
    # Every model call is its own generation with the model and token counts (baseline requirement).
    for g in kinds["LLM"]:
        a = _attrs(g)
        assert a.get("llm.model_name") and a.get("llm.token_count.total", 0) > 0
    # Gateway decisions sit on tool spans, and denied calls are warnings, not silent.
    tools = {s.name for s in kinds["TOOL"]}
    assert {"usage_specialist", "run_code", "run_sql", "submit_findings"} <= tools
    denied = [s for s in kinds["TOOL"] if '"decision": "deny"' in str(_attrs(s).get("langfuse.observation.metadata.gateway"))]
    assert denied and all(_attrs(s).get("langfuse.observation.level") == "WARNING" for s in denied)
    # The root output is what a reviewer needs at a glance.
    out = str(_attrs(root).get("langfuse.observation.output"))
    assert "verdict" in out and "headline" in out
    # The user id is the pseudonymous id, not an email, and nothing leaks PII.
    assert "@" not in str(_attrs(root).get("user.id"))
    assert "@demo.neocortex" not in _all_text(spans)


def test_drafting_from_a_document_never_exports_its_content(exporter, server, monkeypatch):
    """The uploaded text goes to the model (redacted) but not to the trace backend."""
    import asyncio
    import dataclasses
    import json

    from agents.items import ModelResponse
    from agents.models.interface import Model
    from agents.usage import Usage
    from openai.types.responses import ResponseOutputMessage, ResponseOutputText

    from app import documents, drafting, knowledge

    seen = []

    class Stub(Model):
        async def get_response(self, system_instructions, input, *a, **k):
            seen.append(json.dumps(input, default=str))
            out = {"metrics": [{"area": "Product", "name": "Secret funnel rate", "definition": "Confidential formula words."}]}
            return ModelResponse(output=[ResponseOutputMessage(
                id="m1", type="message", role="assistant", status="completed",
                content=[ResponseOutputText(type="output_text", text=json.dumps(out), annotations=[])])],
                usage=Usage(), response_id=None)

        def stream_response(self, *a, **k):  # pragma: no cover
            raise NotImplementedError

    monkeypatch.setattr(drafting, "settings", dataclasses.replace(drafting.settings, llm_mode_setting="live"))
    monkeypatch.setattr(drafting, "make_model", lambda: Stub())
    doc = documents.read("plan.txt", f"Zebra roadmap. {LEAK}".encode())
    exporter.clear()
    out = asyncio.run(drafting.draft_metrics(doc, 10, {"id": "user-uuid-1", "email": "a@b.c"}))
    try:
        assert out["drafted"] == 1 and drafting.pending("metric")[0]["name"] == "Secret funnel rate"
        assert "Zebra roadmap" in seen[0] and "leak.person@example.com" not in seen[0]
        assert "Secret funnel rate" not in [m["name"] for m in knowledge.approved_metrics()]
        spans = _spans(exporter)
        assert any(s.name == "draft-metrics" for s in spans)
        text = _all_text(spans)
        assert "Zebra roadmap" not in text and "Confidential formula words" not in text
    finally:
        drafting.delete_document(out["document"]["id"])
