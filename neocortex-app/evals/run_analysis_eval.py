"""Run the analysis cases through the whole agent team and score them.

    python -m evals.run_analysis_eval              # prints a table. Nothing is sent to Langfuse.
    python -m evals.run_analysis_eval --langfuse   # also upserts the dataset and records a Langfuse experiment

It always uses the synthetic demo warehouse and the fixture call notes in a throwaway app database, so it
never touches your users, connectors or history. With GEMINI_API_KEY set it uses the real model and costs
money (roughly 25 model calls per case). Without a key it uses the scripted model, which only checks plumbing."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

import yaml
from dotenv import load_dotenv

HERE = Path(__file__).resolve().parent
DATASET = "neocortex-analysis-v0"
NUMERIC_GATE = 0.95      # PRD exit gate for phase 3: seeded-data numeric accuracy


def _setup(use_langfuse: bool) -> None:
    """Environment first: the app reads its settings on import."""
    load_dotenv(HERE.parent / ".env")
    tmp = Path(tempfile.mkdtemp(prefix="nc_eval_"))
    os.environ.update({"APP_DATABASE_URL": f"sqlite:///{(tmp / 'app.db').as_posix()}", "DATA_DATABASE_URL": "",
                       "DATABASE_URL": "", "GRANOLA_API_KEY": "", "DEMO_USERS": "", "ADMIN_EMAIL": "",
                       "ADMIN_PASSWORD": "", "DEMO_PACE_S": "0"})
    if not use_langfuse:
        os.environ.update({"LANGFUSE_PUBLIC_KEY": "", "LANGFUSE_SECRET_KEY": ""})


def _serve():
    """The app in a thread. The scripted model is served by the app itself."""
    import uvicorn

    from app.config import settings
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    object.__setattr__(settings, "port", port)
    server = uvicorn.Server(uvicorn.Config("app.main:app", port=port, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(200):
        if server.started:
            return server
        time.sleep(0.1)
    raise RuntimeError("The app did not start.")


async def analyse(case: dict) -> dict:
    from app import policy, scorers, spike
    from app.pipeline import execute_run
    from app.runs import store
    user = {"id": "eval-pm", "email": "eval@neocortex.invalid", "name": "Eval PM", "role": "pm",
            "policy_json": json.dumps({"sources": case.get("access") or {}}), "identities_json": "{}"}
    run = store.create(case["input"], "pm", user["id"])
    t = time.time()
    await execute_run(run, user)
    role = policy.effective(user)
    out = {"status": run.status, "error": run.error, "report": run.report, "seconds": round(time.time() - t, 1),
           "tokens": run.usage["input_tokens"] + run.usage["output_tokens"], "requests": run.usage["requests"]}
    if run.status == "done":
        out["scores"] = scorers.run_scores(run.report, run.queries, run.verification, role)
        out["pii_lines"] = scorers.pii_lines(run.report)
        if case["expected"].get("ground_truth"):
            truth = spike.score_run(run.report, run.queries)
            rows = (truth or {}).get("rows") or []
            # a figure the report does not give counts as wrong, so both sizing numbers must be there
            missing = {"Lost orders (base)", "Revenue at stake (base, USD)"} - {r["metric"] for r in rows}
            out["scores"]["numeric_accuracy"] = round(sum(r["ok"] for r in rows) / (len(rows) + len(missing)), 3)
    return out


def checks(expected: dict, output: dict) -> dict[str, float]:
    """1 or 0 for each thing the case expects."""
    if output.get("status") != "done":
        return {"finished": 0.0}
    r = output["report"]
    out = {"finished": 1.0}
    if "verdicts" in expected:
        out["verdict_expected"] = float(r["verdict"] in expected["verdicts"])
    if "confidence_not" in expected:
        out["confidence_honest"] = float(r["confidence"] not in expected["confidence_not"])
    if "gap_mentions" in expected:
        out["gap_named"] = float(expected["gap_mentions"] in " ".join(r.get("access_gaps") or []))
    if expected.get("cannot_size"):
        out["did_not_invent_a_size"] = float(not r["sizing"]["can_size"])
    return out


def _all_scores(expected: dict, output: dict) -> dict[str, float]:
    return {**checks(expected, output), **(output.get("scores") or {})}


def _langfuse_experiment(cases: list[dict]) -> None:
    from langfuse import Evaluation

    from app import tracing
    client = tracing.client()
    if client is None:
        sys.exit("Langfuse is not configured. Set LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY in .env.")
    client.create_dataset(name=DATASET, description="NeoCortex analysis cases on seeded data. Draft, unreviewed.")
    for case in cases:                    # a fixed id makes this an upsert, not a second copy
        client.create_dataset_item(dataset_name=DATASET, id=f"{DATASET}-{case['id']}",
                                   input={"hypothesis": case["input"], "access": case.get("access") or {}},
                                   expected_output=case["expected"], metadata={"case": case["id"], "note": case.get("note", "")})

    async def task(*, item, **_):
        meta, given = item.metadata, item.input
        return await analyse({"id": meta["case"], "input": given["hypothesis"], "access": given["access"],
                              "expected": item.expected_output})

    def score(*, output, expected_output, **_):
        return [Evaluation(name=k, value=float(v)) for k, v in _all_scores(expected_output, output or {}).items()]

    result = client.get_dataset(DATASET).run_experiment(
        name="neocortex-analysis", task=task, evaluators=[score], max_concurrency=1)
    print(result.format())
    client.flush()


async def _local(cases: list[dict]) -> int:
    totals: dict[str, list[float]] = {}
    for case in cases:
        out = await analyse(case)
        scores = _all_scores(case["expected"], out)
        for k, v in scores.items():
            totals.setdefault(k, []).append(v)
        bad = [k for k, v in scores.items() if v < 1]
        print(f"{case['id']:<30} {out['status']:<7} {out['seconds']:>6}s {out['requests']:>3} calls "
              f"{'ok' if not bad else 'FAIL: ' + ', '.join(bad)}" + (f"  {out['error']}" if out["error"] else ""))
        for line in out.get("pii_lines") or []:
            print(f"    redactor would change: {line[:200]}")
    print("\nAverages")
    for k, v in totals.items():
        print(f"  {k:<24} {sum(v) / len(v):.3f}  ({len(v)} case(s))")
    numeric = totals.get("numeric_accuracy") or [0.0]
    passed = sum(numeric) / len(numeric) >= NUMERIC_GATE and all(min(v) == 1 for k, v in totals.items() if k != "numeric_accuracy")
    print("\nPASS" if passed else "\nFAIL")
    return 0 if passed else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--langfuse", action="store_true", help="record the dataset and experiment in Langfuse")
    args = parser.parse_args()
    _setup(args.langfuse)
    sys.path.insert(0, str(HERE.parent))
    cases = yaml.safe_load((HERE / "analysis_cases.yaml").read_text(encoding="utf-8"))

    from app.config import settings
    print(f"Model: {settings.llm_model if settings.llm_mode == 'live' else 'scripted demo model'} | {len(cases)} cases\n")
    server = _serve()                     # starting the app also seeds the demo data and the dictionary
    try:
        if args.langfuse:
            _langfuse_experiment(cases)
            return 0
        return asyncio.run(_local(cases))
    finally:
        server.should_exit = True


if __name__ == "__main__":
    sys.exit(main())
