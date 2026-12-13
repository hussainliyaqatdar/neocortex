"""Score the input check against the labelled cases.

    python -m evals.run_hypothesis_eval            # the real check: model judge if a key is set, else rules
    python -m evals.run_hypothesis_eval --rules    # rules only, no model calls

Exits 1 when accuracy is below the threshold. No analysis is started and nothing is written to the app database.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

import yaml

CASES = Path(__file__).with_name("hypothesis_cases.yaml")


async def evaluate(rules_only: bool) -> list[dict]:
    from app import intake
    out = []
    for case in yaml.safe_load(CASES.read_text(encoding="utf-8")):
        v = intake.strict_rules(case["text"]) if rules_only else await intake.check(case["text"], "eval-runner")
        out.append({**case, "got": v.accepted, "category": v.category, "method": v.method, "suggestion": v.suggestion})
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--rules", action="store_true", help="use the rules only")
    ap.add_argument("--min-accuracy", type=float, default=0.9)
    args = ap.parse_args()

    if not args.rules:
        from sqlalchemy import inspect

        from app import appdb, prompts
        if not inspect(appdb.engine()).has_table("prompt_versions"):   # the app has not run since prompts became editable
            prompts._active_rows = dict
    from app import tracing
    tracing.setup()
    results = asyncio.run(evaluate(args.rules))
    tracing.shutdown()

    wrong = [r for r in results if r["got"] != r["accept"]]
    accuracy = 1 - len(wrong) / len(results)
    print(f"{len(results)} cases, accuracy {accuracy:.0%}")
    print(f"wrongly rejected: {sum(r['accept'] for r in wrong)}, wrongly accepted: {sum(not r['accept'] for r in wrong)}")
    print("decided by:", {m: sum(r["method"] == m for r in results) for m in sorted({r["method"] for r in results})})
    for r in wrong:
        print(f"  expected {'accept' if r['accept'] else 'reject'} ({r['category']}, {r['method']}): {r['text']}")
    return 0 if accuracy >= args.min_accuracy else 1


if __name__ == "__main__":
    sys.exit(main())
