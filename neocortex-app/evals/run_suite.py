"""Run the eval suite from a terminal and print each eval's pass rate.

    python -m evals.run_suite                      # every eval, 10 runs each, saved to the app database in .env
    python -m evals.run_suite --only pos-nrr,neg-no-events --runs 3
    python -m evals.run_suite --group ontology     # agent, ontology or intake
    python -m evals.run_suite --throwaway          # use a temporary database: nothing is saved to yours

The same runs can be started from the internal panel (Traces and evals). Results land in the same table either way.
With GEMINI_API_KEY set this calls the real model: an agent eval is about 30 model calls per run, so the default
(11 agent evals x 10 runs) is roughly 3,000 calls. Without a key the scripted demo model answers, which checks that
the plumbing works and nothing more: its answers are canned, so most agent evals fail by design."""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
import tempfile
from pathlib import Path

from dotenv import load_dotenv

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--runs", type=int, default=10)
    ap.add_argument("--only", default="", help="comma-separated eval ids")
    ap.add_argument("--group", default="", help="agent, ontology or intake")
    ap.add_argument("--throwaway", action="store_true", help="use a temporary app database")
    ap.add_argument("--yes", action="store_true", help="do not ask before spending model calls")
    args = ap.parse_args()
    load_dotenv(HERE.parent / ".env")
    if args.throwaway:
        tmp = Path(tempfile.mkdtemp(prefix="nc_suite_"))
        os.environ.update({"APP_DATABASE_URL": f"sqlite:///{(tmp / 'app.db').as_posix()}", "DATA_DATABASE_URL": "",
                           "DATABASE_URL": "", "DEMO_USERS": "", "ADMIN_EMAIL": "", "ADMIN_PASSWORD": "",
                           "INTERNAL_ADMIN_EMAIL": "", "INTERNAL_ADMIN_PASSWORD": "", "RESEND_API_KEY": "", "SMTP_HOST": ""})
    os.environ["DEMO_PACE_S"] = "0"

    from app import appdb, evalsuite
    from app.config import settings
    from evals.run_analysis_eval import _serve

    ids = [c["id"] for c in evalsuite.cases()
           if (not args.only or c["id"] in args.only.split(",")) and (not args.group or c["group"] == args.group)]
    if not ids:
        sys.exit("No eval matches.")
    cost = evalsuite.cost_note(ids, args.runs)
    print(f"{len(ids)} evals x {args.runs} runs | model: {settings.eval_model if settings.eval_api_key else settings.llm_model if settings.llm_mode == 'live' else 'scripted demo model'}")
    if cost["live"] and cost["model_calls"] and not args.yes:
        if input(f"About {cost['model_calls']:,} calls to the live model. Type yes to go on: ").strip().lower() != "yes":
            return 1
    server = _serve()                       # starts the app: the database, tracing, and the scripted model's endpoint
    try:
        appdb.init()
        evalsuite.JOB.clear()
        evalsuite.JOB.update(status="running")
        asyncio.run(evalsuite._batch(ids, args.runs, appdb.new_id()))
        print(f"\n{'eval':<28}{'group':<10}{'passed':>8}  rate")
        for row in evalsuite.board(args.runs):
            if row["id"] in ids:
                rate = "-" if row["rate"] is None else f"{row['rate']:.0%}"
                print(f"{row['id']:<28}{row['group']:<10}{row['passed']:>4}/{row['runs']:<3}  {rate}"
                      + (f"   fails: {', '.join(row['failing'])}" if row["failing"] else ""))
        links = evalsuite.langfuse_links()
        if links:
            print("\nLangfuse dashboards:", links["dashboards"])
        return 0 if evalsuite.JOB.get("status") == "done" else 1
    finally:
        server.should_exit = True


if __name__ == "__main__":
    sys.exit(main())
