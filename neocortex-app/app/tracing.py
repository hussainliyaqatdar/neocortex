"""Tracing setup (Langfuse Cloud).

The Agents SDK exports traces to OpenAI by default. We remove that exporter and send OpenTelemetry spans
to Langfuse Cloud only, using the OpenInference OpenAI Agents instrumentation (the integration Langfuse documents).
It gives us agent, generation (model, tokens) and tool spans, correctly nested, with no manual work.

What this module adds on top, following Langfuse's "what does a good trace look like" guidance:
- One trace per analysis run, stable verb-first names, a readable root input and output.
- A pseudonymous user id (never an email), the environment and the release.
- Gateway decisions (allow, deny, masked columns, rows) written onto each tool span.
- Errors marked as ERROR with a message, and scores with the right data type.
- Redaction at two layers (SDK mask and export mask) plus a content gate: if a run touched a source that is
  not approved for the cloud, only the structure of the trace is exported, never the content.

If Langfuse keys are missing, tracing is switched off entirely (nothing leaves the process)."""
from __future__ import annotations

import contextlib
import json
import logging
import re
from typing import Any

from agents.tracing import set_trace_processors, set_tracing_disabled

from .config import settings
from .redact import redactor

log = logging.getLogger("neocortex.tracing")
_client: Any = None
_ready = False

TRACE_NAME = "test-hypothesis"
GATE_KEY = "content_exported"  # propagated as trace metadata so every span of a run carries the gate

# Attributes that carry content. Token counts and model settings are kept: they are not content.
_CONTENT_KEY = re.compile(r"(input|output|message|prompt|arguments|parameters|content)", re.I)
_KEEP_KEY = re.compile(r"(token_count|invocation_parameters|mime_type|\.kind$|content_exported)", re.I)


def _is_content_key(k: str) -> bool:
    return bool(_CONTENT_KEY.search(k)) and not _KEEP_KEY.search(k)


def _withheld(attrs: dict) -> bool:
    # Metadata values are stored JSON-encoded, so the string false arrives as "false" with quotes.
    return any(k.endswith(GATE_KEY) and str(v).strip('"').lower() == "false" for k, v in attrs.items())


def _mask_spans(*, params):  # Langfuse export-stage hook
    from langfuse.types import MaskOtelSpansResult, OtelSpanPatch
    patches = {}
    try:
        spans = params.spans
        # Withhold content for the whole trace if any span in this batch carries the gate.
        gated = {ident.trace_id for ident, s in spans.items() if _withheld(s.attributes or {})}
        for ident, span in spans.items():
            attrs = span.attributes or {}
            if ident.trace_id in gated or _withheld(attrs):
                drop = tuple(k for k in attrs if _is_content_key(k))
                if drop:
                    patches[ident] = OtelSpanPatch(delete_attributes=drop)
                continue
            sets = {}
            for k, v in attrs.items():
                if isinstance(v, str):
                    nv = redactor.text(v)
                    if nv != v:
                        sets[k] = nv
            if sets:
                patches[ident] = OtelSpanPatch(set_attributes=sets)
    except Exception:  # noqa: BLE001 - fail closed: drop all content-like attributes
        for ident, span in params.spans.items():
            drop = tuple(k for k in (span.attributes or {}) if _is_content_key(k))
            patches[ident] = OtelSpanPatch(delete_attributes=drop)
    return MaskOtelSpansResult(span_patches=patches)


def _mask_data(*, data, **_):  # Langfuse SDK-level mask for inputs and outputs we set ourselves
    return redactor.obj(data)


def setup(span_exporter: Any = None) -> None:
    """Idempotent. Call once at startup, after the environment is loaded."""
    global _client, _ready
    if _ready:
        return
    _ready = True
    # Always remove the default OpenAI exporter.
    set_trace_processors([])
    if not settings.langfuse_enabled and span_exporter is None:
        set_tracing_disabled(True)
        log.info("Langfuse keys not set: tracing disabled, nothing is exported.")
        return
    from langfuse import Langfuse
    from openinference.instrumentation.openai_agents import OpenAIAgentsInstrumentor

    kwargs: dict[str, Any] = dict(mask=_mask_data, mask_otel_spans=_mask_spans,
                                  environment=settings.environment, release=settings.release)
    if span_exporter is not None:
        kwargs["span_exporter"] = span_exporter
        kwargs.update(public_key="pk-test", secret_key="sk-test", host="http://localhost:9")
    else:
        kwargs.update(public_key=settings.langfuse_public_key, secret_key=settings.langfuse_secret_key,
                      host=settings.langfuse_host)
    _client = Langfuse(**kwargs)
    set_tracing_disabled(False)          # an earlier setup without keys may have switched it off
    OpenAIAgentsInstrumentor().instrument()
    log.info("Langfuse tracing on (%s, environment=%s, release=%s).", settings.langfuse_host,
             settings.environment, settings.release)


def client():
    return _client


def enabled() -> bool:
    return _client is not None


def annotate(name: str, *, decision: str | None = None, reason: str | None = None, **meta: Any) -> None:
    """Write a gateway decision onto the span that is currently active (what the agent was allowed to see).

    Sets OpenTelemetry attributes directly. Langfuse's update helpers would overwrite the observation type,
    and the instrumentation already marks these spans as tools. Does nothing when tracing is off."""
    if _client is None:
        return
    try:
        from opentelemetry import trace as otel
        span = otel.get_current_span()
        if not span.is_recording():
            return
        md: dict[str, Any] = {"action": name}
        if decision:
            md["decision"] = decision
        for k, v in meta.items():
            if v not in (None, "", [], {}):
                md[k] = v if isinstance(v, (int, float, bool)) else redactor.obj(v)
        # Langfuse reads observation metadata from attributes under this prefix, with JSON-encoded values.
        span.set_attribute("langfuse.observation.metadata.gateway", json.dumps(md, default=str))
        if decision == "deny":
            span.set_attribute("langfuse.observation.level", "WARNING")
            span.set_attribute("langfuse.observation.status_message", redactor.text(reason or "denied by the gateway")[:300])
    except Exception:  # noqa: BLE001 - tracing must never break a run
        pass


@contextlib.contextmanager
def tool_span(name: str, input_: Any = None):
    """A tool span for a gateway call made from inside code mode, so each call shows its own decision."""
    if _client is None:
        yield
        return
    with _client.start_as_current_observation(name=name, as_type="tool", input=input_):
        yield


class TraceHandle:
    def __init__(self, trace_id: str | None = None, url: str | None = None, span: Any = None):
        self.trace_id, self.url, self._span = trace_id, url, span

    def finish(self, output: Any, *, error: str | None = None, metadata: dict | None = None) -> None:
        """Set the root output (what a reviewer needs at a glance). Failed runs are marked ERROR."""
        if self._span is None:
            return
        try:
            kw: dict[str, Any] = {"output": output}
            if metadata:
                kw["metadata"] = metadata
            if error:
                kw.update(level="ERROR", status_message=error[:300])
            self._span.update(**kw)
        except Exception:  # noqa: BLE001
            pass

    def score(self, name: str, value: float, comment: str | None = None, *, boolean: bool = False) -> None:
        if _client is None or not self.trace_id:
            return
        try:
            _client.create_score(name=name, value=float(value), trace_id=self.trace_id, comment=comment,
                                 data_type="BOOLEAN" if boolean else "NUMERIC")
        except Exception:  # noqa: BLE001
            pass


@contextlib.contextmanager
def run_trace(run_id: str, user_id: str, hypothesis: str, mode: str, *, model: str = "", role: str = "",
              share_content: bool = True, name: str = TRACE_NAME, tags: tuple[str, ...] = ("ask",),
              prompts_used: str = "built-in", extra: dict | None = None):
    """Wrap one analysis run in a single Langfuse trace and yield a TraceHandle.

    user_id is the pseudonymous NeoCortex user id. share_content=False exports structure only."""
    if _client is None:
        yield TraceHandle()
        return
    from langfuse import propagate_attributes
    meta = {"run_id": run_id, "llm_mode": mode, "llm_model": model[:100], "role": role, GATE_KEY: str(share_content).lower(),
            "prompt_versions": prompts_used[:200], **{k: str(v)[:100] for k, v in (extra or {}).items()}}
    root_in = {"hypothesis": redactor.text(hypothesis)} if share_content else {"hypothesis": "[withheld: a source in this run is not approved for the cloud]"}
    with propagate_attributes(user_id=user_id, trace_name=name, tags=list(tags), metadata=meta):
        with _client.start_as_current_observation(name=name, as_type="chain", input=root_in) as span:
            tid = _client.get_current_trace_id()
            try:
                url = _client.get_trace_url(trace_id=tid)
            except Exception:  # noqa: BLE001
                url = None
            yield TraceHandle(tid, url, span)


def flush() -> None:
    if _client is not None:
        try:
            _client.flush()
        except Exception:  # noqa: BLE001
            pass


def shutdown() -> None:
    """Flush and stop the exporter threads. Called when the app stops so the last traces are not lost."""
    if _client is not None:
        try:
            _client.shutdown()
        except Exception:  # noqa: BLE001
            pass
