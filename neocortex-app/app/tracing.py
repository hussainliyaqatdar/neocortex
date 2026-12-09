"""Tracing setup. The Agents SDK exports traces to OpenAI by default. We remove that exporter and
send OpenTelemetry spans to Langfuse Cloud only, with redaction applied again at export time.

If Langfuse keys are missing, tracing is switched off entirely (nothing leaves the process)."""
from __future__ import annotations

import contextlib
import logging
from typing import Any

from agents.tracing import set_trace_processors, set_tracing_disabled

from .config import settings
from .redact import redactor

log = logging.getLogger("neocortex.tracing")
_client: Any = None
_ready = False


def _mask_spans(*, params):  # Langfuse export-stage hook
    from langfuse.types import MaskOtelSpansResult, OtelSpanPatch
    patches = {}
    try:
        for ident, span in params.spans.items():
            sets = {}
            for k, v in (span.attributes or {}).items():
                if isinstance(v, str):
                    nv = redactor.text(v)
                    if nv != v:
                        sets[k] = nv
            if sets:
                patches[ident] = OtelSpanPatch(set_attributes=sets)
    except Exception:  # noqa: BLE001 - fail closed: drop all content-like attributes
        for ident, span in params.spans.items():
            drop = tuple(k for k in (span.attributes or {}) if any(s in k for s in ("input", "output", "content", "prompt")))
            patches[ident] = OtelSpanPatch(delete_attributes=drop)
    return MaskOtelSpansResult(span_patches=patches)


def _mask_data(*, data, **_):  # Langfuse SDK-level mask for inputs and outputs we set ourselves
    return redactor.obj(data)


def setup(span_exporter: Any = None) -> None:
    """Idempotent. Call once at startup."""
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

    kwargs: dict[str, Any] = dict(mask=_mask_data, mask_otel_spans=_mask_spans, environment="phase0")
    if span_exporter is not None:
        kwargs["span_exporter"] = span_exporter
        kwargs.update(public_key="pk-test", secret_key="sk-test", host="http://localhost:9")
    else:
        kwargs.update(public_key=settings.langfuse_public_key, secret_key=settings.langfuse_secret_key,
                      host=settings.langfuse_host)
    _client = Langfuse(**kwargs)
    OpenAIAgentsInstrumentor().instrument()
    log.info("Langfuse tracing on (%s).", settings.langfuse_host)


def client():
    return _client


def enabled() -> bool:
    return _client is not None


class TraceHandle:
    def __init__(self, trace_id: str | None = None, url: str | None = None, span: Any = None):
        self.trace_id, self.url, self._span = trace_id, url, span

    def finish(self, output: Any) -> None:
        if self._span is not None:
            try:
                self._span.update(output=output)
            except Exception:  # noqa: BLE001
                pass

    def score(self, name: str, value: float, comment: str | None = None) -> None:
        if _client is not None and self.trace_id:
            try:
                _client.create_score(name=name, value=float(value), trace_id=self.trace_id, comment=comment)
            except Exception:  # noqa: BLE001
                pass


@contextlib.contextmanager
def run_trace(run_id: str, role: str, hypothesis: str, mode: str):
    """Wrap one analysis run in a single Langfuse trace and yield a TraceHandle."""
    if _client is None:
        yield TraceHandle()
        return
    from langfuse import propagate_attributes
    with propagate_attributes(user_id=role, session_id=run_id, trace_name="neocortex_run",
                              tags=["phase0", f"llm:{mode}"], metadata={"run_id": run_id}):
        with _client.start_as_current_observation(name="neocortex_run", as_type="span",
                                                  input={"hypothesis": redactor.text(hypothesis)}) as span:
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
