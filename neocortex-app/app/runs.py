"""Run records: event log, evidence (queries), results. Live runs are held in memory and every finished
run is saved to the app database, so history survives restarts and redeploys (with a Postgres app database)."""
from __future__ import annotations

import json
import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import insert, select, update

from . import appdb


COST_IN = float(os.getenv("COST_IN_PER_M", "1.5"))    # USD per million input tokens (standard-rate assumption)
COST_OUT = float(os.getenv("COST_OUT_PER_M", "7.5"))  # USD per million output tokens


def cost_usd(run) -> float | None:
    """Estimated model cost of one analysis. None for scripted demo runs, which cost nothing."""
    if run.llm_mode != "live":
        return None
    u = run.usage
    return round((u["input_tokens"] * COST_IN + u["output_tokens"] * COST_OUT) / 1e6, 4)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Run:
    id: str
    hypothesis: str
    role: str
    user_id: str | None = None
    org_id: str | None = None
    warehouse_id: str = ""         # the warehouse this analysis reads. Empty means the default one.
    warehouse_name: str = ""
    share_content: bool = True     # False when a source in this run is not approved for the cloud
    synthetic: bool = True         # read the synthetic demo warehouse, so there is a known answer to check against
    prompt_versions: dict = field(default_factory=dict)   # edited prompts in use. Empty means all built-in.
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
    saved: dict = field(default_factory=dict)   # named values code saved for the sizing step. Not sent to the model.
    started_ts: float = field(default_factory=time.time)
    trace_tags: tuple = ()                      # extra Langfuse tags, for example an eval case id
    trace_meta: dict = field(default_factory=dict)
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
            "id": self.id, "hypothesis": self.hypothesis, "role": self.role, "user_id": self.user_id, "created_at": self.created_at,
            "status": self.status, "llm_mode": self.llm_mode, "model": self.model, "spec": self.spec,
            "findings": self.findings, "report": self.report, "verification": self.verification,
            "usage": self.usage, "trace_url": self.trace_url, "error": self.error, "elapsed_s": self.elapsed_s,
            "queries": self.queries, "org_id": self.org_id, "share_content": self.share_content,
            "synthetic": self.synthetic, "prompt_versions": self.prompt_versions,
            "warehouse_id": self.warehouse_id, "warehouse_name": self.warehouse_name,
        }
        if include_events:
            d["events"] = self.events
        return d


class RunStore:
    def __init__(self) -> None:
        self._runs: dict[str, Run] = {}
        self._lock = threading.Lock()

    def create(self, hypothesis: str, role: str, user_id: str | None = None, org_id: str | None = None) -> Run:
        run = Run(id=uuid.uuid4().hex[:10], hypothesis=hypothesis, role=role, user_id=user_id, org_id=org_id)
        with self._lock:
            self._runs[run.id] = run
        self.persist(run)
        return run

    def get(self, run_id: str) -> Run | None:
        return self._runs.get(run_id)

    def list(self, user_id: str | None = None, *, org_id: str | None = None) -> list[Run]:
        """user_id=None returns every user's runs. org_id=None spans organizations (internal panel only)."""
        runs = [r for r in list(self._runs.values())
                if (user_id is None or r.user_id == user_id) and (org_id is None or r.org_id == org_id)]
        return sorted(runs, key=lambda r: r.created_at, reverse=True)

    def runs_today(self) -> int:
        today = datetime.now(timezone.utc).date().isoformat()
        return sum(1 for r in self._runs.values() if r.created_at.startswith(today) and r.llm_mode == "live")

    def persist(self, run: Run) -> None:
        data = json.dumps(run.to_dict(), default=str)
        try:
            with appdb.engine().begin() as c:
                n = c.execute(update(appdb.runs_table).where(appdb.runs_table.c.id == run.id).values(
                    status=run.status, hypothesis=run.hypothesis, data_json=data)).rowcount
                if not n:
                    c.execute(insert(appdb.runs_table).values(
                        id=run.id, user_id=run.user_id, org_id=run.org_id, created_at=run.created_at, status=run.status,
                        hypothesis=run.hypothesis, data_json=data))
        except Exception:  # noqa: BLE001 - history is best effort
            pass

    def load(self, limit: int = 300) -> int:
        """Reload saved runs after a restart. Runs that were still going are marked failed."""
        with appdb.engine().connect() as c:
            rows = c.execute(select(appdb.runs_table).order_by(appdb.runs_table.c.created_at.desc()).limit(limit)).fetchall()
        for r in rows:
            d = json.loads(r.data_json)
            run = Run(id=d["id"], hypothesis=d["hypothesis"], role=d["role"], user_id=d.get("user_id"),
                      created_at=d["created_at"], status=d["status"], llm_mode=d.get("llm_mode", "fake"),
                      model=d.get("model", ""), events=d.get("events", []), queries=d.get("queries", {}),
                      spec=d.get("spec"), findings=d.get("findings", []), report=d.get("report"),
                      verification=d.get("verification"), usage=d.get("usage", run_usage()), trace_url=d.get("trace_url"),
                      error=d.get("error"), elapsed_s=d.get("elapsed_s"), org_id=r.org_id,
                      share_content=d.get("share_content", True), synthetic=d.get("synthetic", True),
                      prompt_versions=d.get("prompt_versions") or {}, warehouse_id=d.get("warehouse_id", ""),
                      warehouse_name=d.get("warehouse_name", ""))
            if run.status in ("queued", "running"):
                run.status, run.error = "failed", "The server restarted while this run was in progress."
            self._runs[run.id] = run
        return len(rows)


def run_usage() -> dict:
    return {"requests": 0, "input_tokens": 0, "output_tokens": 0}


store = RunStore()
