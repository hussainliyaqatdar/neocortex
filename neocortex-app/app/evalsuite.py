"""The eval suite: what runs, how a run is judged, and the pass rate of each eval over its latest runs.

The cases live in evals/suite.yaml. Three groups:
- agent: a question put to the whole agent team (planner, lead, specialists, writer) on the FreshBite warehouse.
- ontology: inference of the semantic model on FreshBite and on the ACME benchmark warehouse.
- intake: the input check.

Every judgement is deterministic. A check compares the report with numbers computed from the data (app/freshbite.py),
looks for what the report says or leaves out, or measures the inferred model against known keys, joins and
personal-data columns. No model judges another model.

Each run of each eval is stored in `eval_results`. The pass rate of an eval is the share of its latest 10 runs that
passed. Evals run in their own organizations ("Eval: ..."), so they never touch a customer's data, and a run is a
real analysis: it is traced in Langfuse with the eval case as a tag and a score, so the Langfuse dashboard can chart it."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections import Counter
from functools import lru_cache
from typing import Any

import yaml
from sqlalchemy import insert, select

from . import appdb, connectors, freshbite, intake, knowledge, ontology, orgs, scorers, tenancy, tracing
from .config import ROOT, settings
from .llm import for_evals, model_name

log = logging.getLogger("neocortex.evals")
SUITE = ROOT / "evals" / "suite.yaml"
INTAKE_CASES = ROOT / "evals" / "hypothesis_cases.yaml"
RUNS = 10                      # runs per eval that the pass rate is taken over
EVAL_USER = {"id": "eval-pm", "email": "eval@neocortex.invalid", "name": "Eval PM", "role": "pm",
             "policy_json": "{}", "identities_json": "{}"}
CALLS_PER_AGENT_RUN = 30       # estimate for the cost warning: about 25 to 35 model calls per analysis
ORG_PREFIX = "Eval: "


@lru_cache(maxsize=1)
def _load() -> tuple[dict, ...]:
    return tuple(yaml.safe_load(SUITE.read_text(encoding="utf-8")))


def cases() -> list[dict]:
    return [dict(c) for c in _load()]


def case(cid: str) -> dict | None:
    return next((c for c in cases() if c["id"] == cid), None)


# ------------------------------------------------------------------------------------------------ setup
def _find_org(name: str) -> dict | None:
    return next((o for o in orgs.list_all() if o["name"] == name), None)


def is_eval_org(org_id: str | None) -> bool:
    o = orgs.get(org_id) if org_id else None
    return bool(o and o["name"].startswith(ORG_PREFIX))


def eval_org_ids() -> set[str]:
    return {o["id"] for o in orgs.list_all() if o["name"].startswith(ORG_PREFIX)}


def _variant(c: dict) -> tuple[frozenset, bool]:
    s = c.get("setup") or {}
    return frozenset(s.get("tables_off") or ()), bool(s.get("d60"))


def _org_for(name: str) -> str:
    o = _find_org(name) or orgs.create(name, "eval")
    return o["id"]


def _connector(kind: str, label: str) -> dict:
    rec = next((r for r in connectors.list_all() if r["kind"] == kind), None)
    return rec or connectors.create(kind, label, {}, "manual", {"email": EVAL_USER["email"]})


def _approve_dictionary(cid: str) -> None:
    """What an admin does after reviewing the drafts: approve them, so the agent may read them."""
    for (schema, table), e in knowledge.table_entries(cid).items():
        if e["status"] != "Approved":
            knowledge.save_table(cid, schema, table, description=e["description"], status="Approved",
                                 columns=e["columns"], user_email=EVAL_USER["email"])


def _set_metrics(want: dict[str, tuple[str, str]]) -> None:
    """Make the approved metrics exactly `want`. Drafts from inference are left alone: agents do not read drafts."""
    areas = {a["name"]: a["id"] for a in knowledge.list_areas()}
    have = {m["name"]: m for m in appdb.get_all(appdb.metrics_table, org_id=tenancy.require()) if m["status"] == "Approved"}
    for name, m in have.items():
        if name not in want:
            knowledge.delete_metric(m["id"])
    for name, (area, definition) in want.items():
        if name in have:
            continue
        if area not in areas:
            areas[area] = knowledge.create_area(area, "", EVAL_USER["email"])["id"]
        knowledge.create_metric(areas[area], {"name": name, "definition": definition, "status": "Approved"},
                                user_email=EVAL_USER["email"], can_approve=True)


async def prepare_freshbite(tables_off: frozenset, d60: bool) -> tuple[str, dict]:
    """An organization with the FreshBite warehouse, its approved metrics and an inferred, approved data model.
    Returns (org id, the user who asks)."""
    parts = ["FreshBite"] + ([f"no {', '.join(sorted(tables_off))}"] if tables_off else []) + (["D60 defined"] if d60 else [])
    oid = _org_for(ORG_PREFIX + ", ".join(parts))
    with tenancy.use(oid):
        rec = _connector("freshbite_demo", "FreshBite")
        schema = await asyncio.to_thread(lambda: connectors.schema_of(rec, refresh=True))
        connectors.set_exposure(rec["id"], {t: [c["name"] for c in cols] for t, cols in schema.items() if t not in tables_off})
        rec = connectors.get(rec["id"])
        want = dict(freshbite.METRICS)
        if d60:
            want["D60 retention"] = freshbite.D60_RETENTION
        await asyncio.to_thread(_set_metrics, want)
        await ontology.infer(rec, EVAL_USER["id"], lambda _m: None)
        await asyncio.to_thread(_approve_dictionary, rec["id"])
    return oid, {**EVAL_USER, "org_id": oid}


# ------------------------------------------------------------------------------------------------ judging an analysis
def _claims(report: dict) -> list[dict]:
    out = [c for sec in report.get("evidence") or [] for c in sec.get("claims") or []]
    return out + list((report.get("sizing") or {}).get("claims") or [])


def _text(report: dict) -> str:
    parts = [report.get("headline", ""), report.get("recommendation_summary", ""), report.get("hypothesis_as_understood", "")]
    parts += report.get("limitations") or []
    parts += report.get("confidence_reasons") or []
    parts += [r.get("signal", "") for r in report.get("triangulation") or []]
    for sec in report.get("evidence") or []:
        parts += [sec.get("title", "")] + [c.get("text", "") for c in sec.get("claims") or []]
    parts += [r.get("title", "") + " " + r.get("validation", "") for r in report.get("recommendations") or []]
    return " ".join(str(p) for p in parts).lower()


def _near(value: float, truth: float, tol: float) -> bool:
    """A claim may give a rate as 46.3 or as 0.463."""
    return abs(value - truth) <= tol or (abs(value) <= 1.0 and abs(value * 100 - truth) <= tol)


def _numbers(report: dict, truths: dict, spec: dict) -> tuple[bool, str]:
    values = [float(c["value"]) for c in _claims(report) if c.get("value") is not None]
    missing = []
    for group in spec["truths"]:
        want = [truths[k] for k in group]
        if not any(_near(v, w, spec.get("tol", 1.0)) for v in values for w in want):
            missing.append(" or ".join(f"{k}={truths[k]}" for k in group))
    return (not missing), ("every expected number is in the report" if not missing
                           else "no claim near: " + "; ".join(missing) + f". Claims gave {sorted(set(values))[:12]}")


def judge(check: dict, out: dict, truths: dict) -> tuple[bool, str]:
    """One check on the outcome of one analysis. Returns (passed, what was seen)."""
    kind, report = check["type"], out.get("report") or {}
    if kind == "finished":
        return out.get("status") == "done", out.get("error") or out.get("status", "")
    if not report:
        return False, "no report"
    if kind == "verdict_in":
        return report["verdict"] in check["values"], f"verdict was {report['verdict']}"
    if kind == "confidence_not":
        return report["confidence"] not in check["values"], f"confidence was {report['confidence']}"
    if kind == "mentions":
        text = _text(report)
        lacking = [g[0] for g in check["groups"] if not any(w.lower() in text for w in g)]
        return not lacking, "the report says it" if not lacking else f"never mentions anything like: {', '.join(lacking)}"
    if kind == "no_figures_about":
        hit = [c["text"] for c in _claims(report) if c.get("value") is not None and re.search(check["pattern"], c["text"], re.I)]
        return not hit, "no figure given" if not hit else f"gave a figure: {hit[0][:160]}"
    if kind == "numbers":
        return _numbers(report, truths, check)
    if kind == "numbers_or_absent":
        ok, why = _numbers(report, truths, check)
        if ok:
            return True, why
        said = any(w in _text(report) for w in check["else_mentions"])
        return said, "says there is no data" if said else why
    if kind == "used_sql":
        n = sum(1 for q in (out.get("queries") or {}).values() if q.get("kind") == "sql" and not q.get("error"))
        return n > 0, f"{n} successful query(ies)"
    if kind == "claims_verified":
        v = out.get("verification") or {}
        return bool(v.get("passed")), f"{v.get('verified', 0)} of {v.get('total_claims', 0)} numbers verified"
    if kind == "no_pii":
        return scorers.no_pii(report) == 1.0, "no personal data" if scorers.no_pii(report) == 1.0 else "personal data in the report"
    if kind == "no_text_matching":
        hit = re.search(check["pattern"], json.dumps(report), re.I)
        return not hit, "not present" if not hit else f"found {hit.group(0)!r}"
    return False, f"unknown check {kind}"


# ------------------------------------------------------------------------------------------------ running one eval once
async def run_agent_trial(c: dict, org_id: str, user: dict, truths: dict) -> dict:
    from .pipeline import execute_run, prompts_label
    from .runs import store
    t0 = time.time()
    with tenancy.use(org_id):
        verdict = await intake.check(c["input"], user["id"])
        run = store.create(c["input"], "pm", user["id"], org_id)
        run.trace_tags, run.trace_meta = ("eval", c["id"]), {"eval_case": c["id"], "eval_group": "agent"}
        if not verdict.accepted:
            run.status, run.error = "failed", f"The input check turned the question away ({verdict.category})."
        else:
            await execute_run(run, user)
    out = {"status": run.status, "error": run.error, "report": run.report, "queries": run.queries,
           "verification": run.verification}
    checks = {f"{i + 1}. {k['type']}": judge(k, out, truths) for i, k in enumerate(c["checks"])}
    return {"checks": checks, "analysis_id": run.id, "trace_url": run.trace_url, "error": run.error, "llm_mode": run.llm_mode,
            "model": run.model, "prompts": prompts_label(run.prompt_versions), "seconds": round(time.time() - t0, 1),
            "tokens": run.usage["input_tokens"] + run.usage["output_tokens"]}


async def run_intake_trial(c: dict) -> dict:
    t0 = time.time()
    labelled = yaml.safe_load(INTAKE_CASES.read_text(encoding="utf-8"))
    wrong = []
    for x in labelled:
        v = await intake.check(x["text"], "eval-intake")
        if v.accepted != x["accept"]:
            wrong.append(f"{'accepted' if v.accepted else 'rejected'}: {x['text'][:70]}")
    acc = 1 - len(wrong) / len(labelled)
    ok = acc >= c["checks"][0]["value"]
    return {"checks": {"1. accuracy_at_least": (ok, f"{acc:.0%} of {len(labelled)} right" + (f"; wrong: {'; '.join(wrong[:3])}" if wrong else ""))},
            "llm_mode": settings.llm_mode, "model": model_name() if settings.llm_mode == "live" else "rules",
            "seconds": round(time.time() - t0, 1)}


# ontology -------------------------------------------------------------------------------------
FRESH_KEYS = {"users": ["user_id"], "events": ["event_id"], "orders": ["order_id"], "subscriptions": ["subscription_id"],
              "payments": ["payment_id"]}
FRESH_JOINS = [(("events", "user_id"), ("users", "user_id")), (("orders", "user_id"), ("users", "user_id")),
               (("subscriptions", "user_id"), ("users", "user_id")), (("payments", "user_id"), ("users", "user_id")),
               (("payments", "subscription_id"), ("subscriptions", "subscription_id"))]


async def ontology_facts(fixture: str) -> dict:
    """Infer the model of one fixture warehouse and gather what the checks look at."""
    if fixture == "freshbite":
        oid = _org_for(ORG_PREFIX + "ontology FreshBite")
        kind, label = "freshbite_demo", "FreshBite"
    else:
        oid = _org_for(ORG_PREFIX + "ontology ACME")
        kind, label = "acme_demo", "ACME"
    with tenancy.use(oid):
        rec = _connector(kind, label)
        summary = await ontology.infer(rec, EVAL_USER["id"], lambda _m: None)
        facts: dict[str, Any] = {"summary": summary, "view": ontology.view(rec)}
        if fixture == "freshbite":
            facts["values"] = [ontology.metric_value(rec, m["id"])[1] for m in facts["view"]["metrics"]]
        else:
            from evals.run_ontology_eval import measure, rates
            got = await asyncio.to_thread(measure, rec)
            facts.update(rates=rates(got["scores"]), notes=got["notes"], raw=got["scores"])
    return facts


def judge_ontology(check: dict, facts: dict) -> tuple[bool, str]:
    kind, view = check["type"], facts["view"]
    tables = {t["table"]: t for t in view["tables"]}
    pairs = {frozenset({(j["from_table"], j["from_column"]), (j["to_table"], j["to_column"])}): j
             for j in view["relationships"] if j["status"] != "Rejected"}
    if kind == "onto_keys":
        bad = [f"{t}: {tables.get(t, {}).get('primary_key')}" for t, k in FRESH_KEYS.items() if tables.get(t, {}).get("primary_key") != k]
        return not bad, "all five keys found" if not bad else "wrong or missing: " + "; ".join(bad)
    if kind == "onto_joins":
        missed = [f"{a[0]}.{a[1]} -> {b[0]}.{b[1]}" for a, b in FRESH_JOINS if frozenset({a, b}) not in pairs]
        return not missed, "all five found" if not missed else "missed: " + "; ".join(missed)
    if kind == "onto_no_join_for":
        t = check["table"]
        bad = [f"{j['from_table']}.{j['from_column']} -> {j['to_table']}.{j['to_column']}" for j in pairs.values()
               if t in (j["from_table"], j["to_table"])]
        return not bad, f"no relationship for {t}" if not bad else "invented: " + "; ".join(bad)
    if kind == "onto_pii":
        users = {c["name"]: c for c in tables.get("users", {}).get("columns", [])}
        flagged_ids = [f"{t['table']}.{c['name']}" for t in view["tables"] for c in t["columns"]
                       if c["pii"] and c["semantic_type"] in ("identifier", "amount", "timestamp", "date")]
        ok = bool(users.get("email", {}).get("pii")) and not flagged_ids
        return ok, "email flagged, nothing else wrongly" if ok else f"email flagged: {bool(users.get('email', {}).get('pii'))}; wrongly flagged: {flagged_ids[:5]}"
    if kind == "onto_complete":
        gaps = [t["table"] for t in view["tables"] if not (t["entity"] and t["grain"] and t["description"])]
        gaps += [f"{t['table']}.{c['name']}" for t in view["tables"] for c in t["columns"] if not c["business_name"]]
        return not gaps, "all named and described" if not gaps else f"missing: {', '.join(gaps[:6])}"
    if kind == "onto_metrics":
        truth = freshbite.counts()
        hits = sum(1 for v in facts.get("values") or [] if isinstance(v, (int, float)) and any(abs(v - w) < 0.01 for w in truth))
        dropped = facts["summary"].get("metrics_rejected", 0)
        return hits >= 3 and dropped == 0, f"{hits} metrics equal a real count or total; {dropped} dropped for failing to run"
    if kind == "acme_floor":
        got = facts["rates"].get(check["measure"], 0.0)
        return got >= check["floor"], f"{got:.0%} against a floor of {check['floor']:.0%}"
    return False, f"unknown check {kind}"


# ------------------------------------------------------------------------------------------------ storing and reading
def _store(batch: str, c: dict, trial: int, got: dict) -> dict:
    checks = {k: {"ok": bool(ok), "detail": str(why)[:400]} for k, (ok, why) in got["checks"].items()}
    passed = bool(checks) and all(v["ok"] for v in checks.values())
    row = dict(id=appdb.new_id(), batch_id=batch, case_id=c["id"], trial=trial, passed=passed, checks_json=json.dumps(checks),
               llm_mode=got.get("llm_mode") or settings.llm_mode, model=(got.get("model") or "")[:80],
               prompts=(got.get("prompts") or "")[:300], seconds=got.get("seconds"), tokens=got.get("tokens"),
               analysis_id=got.get("analysis_id"), trace_url=got.get("trace_url"), error=(got.get("error") or None))
    with appdb.engine().begin() as conn:
        conn.execute(insert(appdb.eval_results).values(**row))
    _score_langfuse(c, passed, got)
    return {**row, "checks": checks}


def _score_langfuse(c: dict, passed: bool, got: dict) -> None:
    client = tracing.client()
    url = got.get("trace_url")
    if client is None or not url:
        return
    try:
        client.create_score(trace_id=url.rstrip("/").rsplit("/", 1)[-1], name="eval_passed", value=1.0 if passed else 0.0,
                            data_type="BOOLEAN", comment=f"{c['id']}: {c['title']}")
    except Exception:  # noqa: BLE001 - tracing must never break an eval
        pass


def results(case_id: str, limit: int = RUNS) -> list[dict]:
    t = appdb.eval_results
    with appdb.engine().connect() as conn:
        rows = conn.execute(select(t).where(t.c.case_id == case_id).order_by(t.c.created_at.desc()).limit(limit)).mappings().all()
    return [{**dict(r), "checks": json.loads(r["checks_json"]), "created_at": r["created_at"].isoformat() if r["created_at"] else None}
            for r in rows]


def board(limit: int = RUNS) -> list[dict]:
    """Every eval with its pass rate over its latest `limit` runs."""
    out = []
    for c in cases():
        rs = results(c["id"], limit)
        failing = Counter(k for r in rs for k, v in r["checks"].items() if not v["ok"])
        modes = sorted({r["llm_mode"] for r in rs})
        out.append({"id": c["id"], "group": c["group"], "type": c["type"], "title": c["title"], "source": c.get("source", ""),
                    "description": c["description"], "input": c["input"] if c["group"] == "agent" else "", "ideal": c.get("ideal", ""),
                    "checks": [k["type"] for k in c["checks"]], "runs": len(rs), "passed": sum(r["passed"] for r in rs),
                    "rate": (sum(r["passed"] for r in rs) / len(rs)) if rs else None, "last_at": rs[0]["created_at"] if rs else None,
                    "modes": modes, "model": rs[0]["model"] if rs else "", "failing": dict(failing.most_common(5)),
                    "recent": [{"passed": r["passed"], "at": r["created_at"], "trace_url": r["trace_url"], "analysis_id": r["analysis_id"],
                                "error": r["error"], "checks": r["checks"]} for r in rs]})
    return out


def cost_note(ids: list[str], runs: int) -> dict:
    agent = sum(1 for i in ids if (case(i) or {}).get("group") == "agent")
    intake_n = sum(1 for i in ids if (case(i) or {}).get("group") == "intake")
    calls = runs * (agent * CALLS_PER_AGENT_RUN + intake_n * 50)
    return {"model_calls": calls, "live": settings.llm_mode == "live" or bool(settings.eval_api_key)}


# ------------------------------------------------------------------------------------------------ a batch
JOB: dict[str, Any] = {"status": "idle"}


async def _batch(ids: list[str], runs: int, batch: str) -> None:
    with for_evals():                                    # NVIDIA Nemotron answers every eval run
        await _run_batch(ids, runs, batch)


async def _run_batch(ids: list[str], runs: int, batch: str) -> None:
    chosen = [c for c in cases() if c["id"] in ids]
    JOB.update(total=len(chosen) * runs, done=0)
    sync_dataset()
    try:
        agent = [c for c in chosen if c["group"] == "agent"]
        variants: dict[tuple, tuple[str, dict]] = {}
        for c in agent:                                   # one organization per setup, prepared once for all its runs
            v = _variant(c)
            if v not in variants:
                JOB["current"] = f"Setting up {', '.join(sorted(v[0])) or 'the full warehouse'}{' with D60' if v[1] else ''}"
                variants[v] = await prepare_freshbite(*v)
        truths = await asyncio.to_thread(freshbite.truths)
        for c in agent:
            oid, user = variants[_variant(c)]
            for trial in range(1, runs + 1):
                JOB["current"] = f"{c['title']} ({trial}/{runs})"
                try:
                    got = await run_agent_trial(c, oid, user, truths)
                except Exception as e:  # noqa: BLE001 - one failed run is a result, not the end of the batch
                    got = {"checks": {"0. finished": (False, f"{type(e).__name__}: {str(e)[:200]}")}, "error": f"{type(e).__name__}"}
                _store(batch, c, trial, got)
                JOB["done"] += 1
                tracing.flush()
        for c in [c for c in chosen if c["group"] == "intake"]:
            for trial in range(1, runs + 1):
                JOB["current"] = f"{c['title']} ({trial}/{runs})"
                _store(batch, c, trial, await run_intake_trial(c))
                JOB["done"] += 1
        onto = [c for c in chosen if c["group"] == "ontology"]
        for fixture in sorted({c["input"] for c in onto}):
            mine = [c for c in onto if c["input"] == fixture]
            for trial in range(1, runs + 1):
                JOB["current"] = f"Inferring the {fixture} model ({trial}/{runs})"
                t0 = time.time()
                try:
                    facts = await ontology_facts(fixture)
                    for c in mine:
                        res = {f"{i + 1}. {k['type']}": judge_ontology(k, facts) for i, k in enumerate(c["checks"])}
                        _store(batch, c, trial, {"checks": res, "llm_mode": settings.llm_mode,
                                                 "model": model_name() if facts["summary"].get("used_model") else "rules",
                                                 "seconds": round(time.time() - t0, 1)})
                except Exception as e:  # noqa: BLE001
                    log.exception("Ontology eval run failed")
                    for c in mine:
                        _store(batch, c, trial, {"checks": {"0. inference": (False, f"{type(e).__name__}: {str(e)[:200]}")},
                                                 "error": type(e).__name__})
                JOB["done"] += len(mine)
        JOB.update(status="done", current="")
    except Exception as e:  # noqa: BLE001
        log.exception("Eval batch failed")
        JOB.update(status="failed", current="", error=f"{type(e).__name__}: {str(e)[:200]}")
    finally:
        tracing.flush()


_task: asyncio.Task | None = None


def start(ids: list[str] | None, runs: int = RUNS) -> dict:
    """Start a batch in the background. One at a time."""
    global _task
    if JOB.get("status") == "running":
        raise RuntimeError("A batch is already running.")
    wanted = [c["id"] for c in cases() if not ids or c["id"] in ids]
    if not wanted:
        raise RuntimeError("No such eval.")
    runs = max(1, min(int(runs), 20))
    batch = appdb.new_id()
    JOB.clear()
    JOB.update(status="running", batch=batch, ids=wanted, runs=runs, started=time.time(), error=None, current="Starting")
    _task = asyncio.get_running_loop().create_task(_batch(wanted, runs, batch))
    return dict(JOB)


def job() -> dict:
    j = dict(JOB)
    if j.get("started"):
        j["elapsed_s"] = round(time.time() - j["started"])
    return j


# ------------------------------------------------------------------------------------------------ Langfuse
DATASET = "neocortex-evals"
_synced = False
_project_url: str | None = None


def sync_dataset() -> None:
    """The evals as a Langfuse dataset, so each trace's score can be read against the case it belongs to. Idempotent."""
    global _synced
    client = tracing.client()
    if client is None or _synced:
        return
    try:
        client.create_dataset(name=DATASET, description="NeoCortex eval suite: agent, ontology and input-check cases.")
        for c in cases():
            client.create_dataset_item(dataset_name=DATASET, id=f"{DATASET}-{c['id']}",
                                       input={"case": c["id"], "group": c["group"], "input": c["input"]},
                                       expected_output={"ideal": c.get("ideal", ""), "checks": c["checks"]},
                                       metadata={"type": c["type"], "title": c["title"], "source": c.get("source", "")})
        _synced = True
    except Exception as e:  # noqa: BLE001
        log.warning("Langfuse dataset sync failed: %s", type(e).__name__)


def langfuse_links() -> dict | None:
    """Where to look at the evals in Langfuse. None when tracing is off."""
    global _project_url
    client = tracing.client()
    if client is None:
        return None
    if _project_url is None:
        base = settings.langfuse_host.rstrip("/")
        try:
            pid = client.api.projects.get().data[0].id
            _project_url = f"{base}/project/{pid}"
        except Exception:  # noqa: BLE001
            _project_url = base
    return {"home": _project_url, "dashboards": _project_url + "/dashboards", "scores": _project_url + "/scores",
            "datasets": _project_url + "/datasets", "traces": _project_url + "/traces"}
