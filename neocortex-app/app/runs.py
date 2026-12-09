"""Run records: event log, evidence (queries), results. In-memory with JSON snapshots.

Phase 0 only. The free Render disk is ephemeral, so history resets on redeploy. Phase 1 moves
this to Postgres."""
from __future__ import annotations

import json
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import settings


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Run:
    id: str
    hypothesis: str
    role: str
    created_at: str = field(default_factory=now_iso)
    status: str = "queued"  # queued, running, done, failed
    llm_mode: str = "fake"
    model: str = ""
    events: list[dict] = field(default_factory=list)
    queries: dict[str, dict] = field(default_factory=dict)
    spec: dict | None = None
    findings: list[dict] = field(default_factory=list)
    report: dict | None = None
    verification: dict | None = None
    usage: dict = field(default_factory=lambda: {"requests": 0, "input_tokens": 0, "output_tokens": 0})
    trace_url: str | None = None
    error: str | None = None
    started_ts: float = field(default_factory=time.time)
    elapsed_s: float | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _counters: dict[str, int] = field(default_factory=dict, repr=False)

    def emit(self, type_: str, **data: Any) -> None:
        with self._lock:
            self.events.append({"seq": len(self.events), "t": round(time.time() - self.started_ts, 1),
                                "type": type_, **data})

    def next_id(self, prefix: str) -> str:
        with self._lock:
            self._counters[prefix] = self._counters.get(prefix, 0) + 1
            return f"{prefix}{self._counters[prefix]}"

    def to_dict(self, include_events: bool = True) -> dict:
        d = {
            "id": self.id, "hypothesis": self.hypothesis, "role": self.role, "created_at": self.created_at,
            "status": self.status, "llm_mode": self.llm_mode, "model": self.model, "spec": self.spec,
            "findings": self.findings, "report": self.report, "verification": self.verification,
            "usage": self.usage, "trace_url": self.trace_url, "error": self.error, "elapsed_s": self.elapsed_s,
            "queries": self.queries,
        }
        if include_events:
            d["events"] = self.events
        return d


class RunStore:
    def __init__(self) -> None:
        self._runs: dict[str, Run] = {}
        self._lock = threading.Lock()

    def create(self, hypothesis: str, role: str) -> Run:
        run = Run(id=uuid.uuid4().hex[:10], hypothesis=hypothesis, role=role)
        with self._lock:
            self._runs[run.id] = run
        return run

    def get(self, run_id: str) -> Run | None:
        return self._runs.get(run_id)

    def list(self) -> list[Run]:
        return sorted(self._runs.values(), key=lambda r: r.created_at, reverse=True)

    def runs_today(self) -> int:
        today = datetime.now(timezone.utc).date().isoformat()
        return sum(1 for r in self._runs.values() if r.created_at.startswith(today) and r.llm_mode == "live")

    def persist(self, run: Run) -> None:
        try:
            Path(settings.runs_dir).mkdir(parents=True, exist_ok=True)
            (Path(settings.runs_dir) / f"{run.id}.json").write_text(
                json.dumps(run.to_dict(), default=str), encoding="utf-8")
        except OSError:
            pass


store = RunStore()
