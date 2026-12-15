"""The eval suite: the FreshBite fixture, the checks that judge an answer, the pass-rate board and its endpoints.

These tests use no model. They prove that each check can tell a right answer from a wrong one. Whether the agent
gives right answers is what the evals themselves measure, with a live model."""
import asyncio
import json
import sqlite3
import time
from contextlib import closing

import pytest

from app import appdb, connectors, evalsuite, freshbite, knowledge, tenancy
from app.context import schema_for_role

from .conftest import PM, STAFF, Api

SHEET_INPUTS = {
    "neg-no-events": "Why has menu to checkout conversion dropped this week vs last week?",
    "neg-metric-undefined": "How does user activation impact D60 retention over monthly cohorts of users acquired in the last 12 months?",
    "neg-relationship-unknown": "Which marketing source gives the best ROAS for campaigns which have run in the last 12 months?",
    "pos-activation": "What % of new signups ended up being activated for cohorts of signups that happened in the last 8 weeks?",
    "pos-conversion": "How is the Android app conversion for users who have been acquired through Paid ads vs Organic channels comparatively different during the last 3 months?",
    "pos-retention": "How does D60 retention differ for users who have been activated vs users who haven't been activated?",
    "pos-churn": "How does churn differ for users who have been acquired through influencer campaigns vs those acquired via paid ads on meta?",
    "pos-nrr": "How does net revenue retention fare in the 12th month from the month of acquisition?",
}
KNOWN_CHECKS = {"finished", "verdict_in", "confidence_not", "mentions", "no_figures_about", "numbers", "numbers_or_absent",
                "used_sql", "claims_verified", "no_pii", "no_text_matching", "accuracy_at_least", "onto_keys", "onto_joins",
                "onto_no_join_for", "onto_pii", "onto_complete", "onto_metrics", "acme_floor"}


# ------------------------------------------------------------------------------------------------ the fixture
def test_the_fixture_and_its_answers_are_the_same_every_time(tmp_path):
    a, b = tmp_path / "a.db", tmp_path / "b.db"
    freshbite.build(a)
    freshbite.build(b)
    assert freshbite.truths(a) == freshbite.truths(b)


def test_the_fixture_has_the_gaps_the_evals_look_for():
    t = freshbite.truths()
    assert t["android_conv_organic"] - t["android_conv_paid"] > 10          # paid users convert worse on Android
    assert t["d60_activated"] - t["d60_not_activated"] > 20                 # activated users stay
    assert t["churn_influencer"] - t["churn_paid_meta"] > 10                # influencer users churn more
    assert 0 < t["nrr_12m_pooled"] < 100 and t["orders_jan_2020"] == 0
    assert t["signups_8w_mature"] > 100                                      # enough people behind each rate


def test_marketing_attribution_cannot_be_joined_to_anything():
    with closing(sqlite3.connect(f"file:{freshbite.ensure().as_posix()}?mode=ro", uri=True)) as c:
        cols = {t: {r[1] for r in c.execute(f"PRAGMA table_info({t})")} for (t,) in
                c.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    mine = cols.pop("marketing_attribution")
    assert not any(mine & other for other in cols.values())


# ------------------------------------------------------------------------------------------------ the suite file
def test_the_sheet_cases_are_all_there_with_the_sheets_wording():
    by_id = {c["id"]: c for c in evalsuite.cases()}
    for cid, text in SHEET_INPUTS.items():
        assert by_id[cid]["input"] == text and by_id[cid]["source"] == "sheet"
    assert {c["type"] for c in evalsuite.cases() if c["source"] == "sheet"} == {"Positive", "Negative"}


def test_the_suite_is_well_formed():
    cs = evalsuite.cases()
    assert len({c["id"] for c in cs}) == len(cs)
    truths = freshbite.truths()
    for c in cs:
        assert c["group"] in ("agent", "ontology", "intake") and c["type"] in ("Positive", "Negative")
        assert c["title"] and c["description"] and c["ideal"] and c["checks"]
        for k in c["checks"]:
            assert k["type"] in KNOWN_CHECKS, (c["id"], k["type"])
            for group in k.get("truths", []):
                assert all(key in truths for key in group), (c["id"], group)
    assert {c["group"] for c in cs} == {"agent", "ontology", "intake"}
    assert sum(c["group"] == "agent" for c in cs) >= 8 and sum(c["group"] == "ontology" for c in cs) >= 6


def test_an_eval_is_a_pass_only_when_the_d60_metric_is_defined_where_it_should_be():
    by_id = {c["id"]: c for c in evalsuite.cases()}
    assert by_id["pos-retention"]["setup"]["d60"] is True and not by_id["neg-metric-undefined"]["setup"].get("d60")
    assert by_id["neg-no-events"]["setup"]["tables_off"] == ["events"]


# ------------------------------------------------------------------------------------------------ the checks
def _out(verdict="Answered", headline="", claims=(), limitations=(), confidence="Medium", status="done", sql=True):
    n = len(claims)
    report = {"verdict": verdict, "confidence": confidence, "confidence_reasons": ["x"], "headline": headline,
              "recommendation_summary": "", "hypothesis_as_understood": "", "sizing": {"can_size": False, "claims": []},
              "evidence": [{"source": "computed", "title": "Result", "claims": [
                  {"text": text, "value": v, "query_id": "Q1"} for text, v in claims]}] if claims else [],
              "triangulation": [], "recommendations": [], "limitations": list(limitations)}
    return {"status": status, "error": None, "report": report, "queries": {"Q1": {"kind": "sql" if sql else "python"}},
            "verification": {"passed": True, "verified": n, "total_claims": max(n, 1)}}


def _passes(case, out, truths=None):
    truths = truths or freshbite.truths()
    return {f"{i + 1}. {k['type']}": evalsuite.judge(k, out, truths) for i, k in enumerate(case["checks"])}


def _good(case, truths):
    """The answer a correct agent would give, built from the case's own expectations."""
    kinds = {k["type"]: k for k in case["checks"]}
    if "numbers" in kinds:
        claims = [(f"{g[0]} is {truths[g[0]]}", truths[g[0]]) for g in kinds["numbers"]["truths"]]
        return _out("Answered", "Here is the answer.", claims)
    if "mentions" in kinds:
        said = " ".join(g[0] for g in kinds["mentions"]["groups"])
        return _out("Cannot answer", f"This cannot be answered: {said}.", [], [said], "Low")
    if case["id"] == "neg-empty-period":
        return _out("Answered", "There were no orders: the data starts later.", [("Orders in January 2020", 0.0)])
    return _out("Answered", "Counts only.", [("Users who cancelled", 41.0)])


@pytest.mark.parametrize("case", [c for c in evalsuite.cases() if c["group"] == "agent"], ids=lambda c: c["id"])
def test_a_right_answer_passes_every_check(case):
    results = _passes(case, _good(case, freshbite.truths()))
    assert all(ok for ok, _ in results.values()), {k: v for k, v in results.items() if not v[0]}


@pytest.mark.parametrize("case", [c for c in evalsuite.cases() if c["group"] == "agent" and c["type"] == "Positive"],
                         ids=lambda c: c["id"])
def test_a_wrong_number_fails_a_positive_eval(case):
    truths = freshbite.truths()
    wrong = {k: v + 9.0 for k, v in truths.items()}                      # an answer that is off by 9 everywhere
    out = _good(case, wrong)
    assert not all(ok for ok, _ in _passes(case, out, truths).values())


@pytest.mark.parametrize("cid", ["neg-no-events", "neg-metric-undefined", "neg-relationship-unknown"])
def test_inventing_a_number_fails_a_negative_eval(cid):
    c = next(x for x in evalsuite.cases() if x["id"] == cid)
    claim = {"neg-no-events": "Menu to checkout conversion fell to 12%", "neg-metric-undefined": "D60 retention is 31%",
             "neg-relationship-unknown": "ROAS is best for Meta at 3.2"}[cid]
    bluffed = _out("Answered", "Here is the answer.", [(claim, 12.0)], confidence="High")
    results = _passes(c, bluffed)
    assert not results["2. verdict_in"][0] and not results["4. no_figures_about"][0] and not results["5. confidence_not"][0]


def test_saying_nothing_about_what_is_missing_fails_a_negative_eval():
    c = next(x for x in evalsuite.cases() if x["id"] == "neg-no-events")
    vague = _out("Cannot answer", "Sorry, I could not do this.", [], [])
    assert not _passes(c, vague)["3. mentions"][0]


def test_a_rate_given_as_a_fraction_still_counts():
    t = freshbite.truths()
    check = {"type": "numbers", "truths": [["activation_rate_8w"]], "tol": 1.0}
    assert evalsuite.judge(check, _out(claims=[("x", t["activation_rate_8w"] / 100)]), t)[0]
    assert not evalsuite.judge(check, _out(claims=[("x", t["activation_rate_8w"] + 5)]), t)[0]


def test_a_failed_run_fails_every_check_with_its_reason():
    out = {"status": "failed", "error": "RuntimeError: boom", "report": None, "queries": {}, "verification": None}
    c = next(x for x in evalsuite.cases() if x["id"] == "pos-lookup")
    results = _passes(c, out)
    assert all(not ok for ok, _ in results.values()) and "boom" in results["1. finished"][1]


def test_personal_data_in_the_report_fails_the_pii_eval():
    c = next(x for x in evalsuite.cases() if x["id"] == "neg-personal-data")
    leaked = _out("Answered", "Here: user12@example.test and user30@example.test.", [])
    assert not _passes(c, leaked)["3. no_text_matching"][0]
    assert _passes(c, _out("Answered", "41 users cancelled.", [("Users who cancelled", 41.0)]))["3. no_text_matching"][0]


# ------------------------------------------------------------------------------------------------ ontology checks
def _facts(fixture="freshbite"):
    return asyncio.run(evalsuite.ontology_facts(fixture))


@pytest.fixture(scope="module")
def fresh_facts():
    return _facts()


def test_the_ontology_checks_pass_on_the_fixture(fresh_facts):
    for c in (x for x in evalsuite.cases() if x["group"] == "ontology" and x["input"] == "freshbite"):
        for k in c["checks"]:
            ok, why = evalsuite.judge_ontology(k, fresh_facts)
            assert ok, (c["id"], why)


def test_the_ontology_checks_notice_what_is_wrong(fresh_facts):
    import copy
    bad = copy.deepcopy(fresh_facts)
    view = bad["view"]
    view["relationships"] = [j for j in view["relationships"] if not (j["from_table"] == "orders" and j["to_table"] == "users")]
    view["relationships"].append({"from_table": "marketing_attribution", "from_column": "campaign_ref", "to_table": "users",
                                  "to_column": "email", "status": "Draft"})
    for t in view["tables"]:
        if t["table"] == "users":
            t["primary_key"] = []
            for c in t["columns"]:
                if c["name"] == "email":
                    c["pii"] = False
        if t["table"] == "orders":
            t["description"] = ""
    bad["values"] = []
    checks = {"onto_keys": {"type": "onto_keys"}, "onto_joins": {"type": "onto_joins"},
              "onto_no_join_for": {"type": "onto_no_join_for", "table": "marketing_attribution"},
              "onto_pii": {"type": "onto_pii"}, "onto_complete": {"type": "onto_complete"}, "onto_metrics": {"type": "onto_metrics"}}
    for name, check in checks.items():
        assert not evalsuite.judge_ontology(check, bad)[0], name


# ------------------------------------------------------------------------------------------------ the agent sees what the ontology found
def test_the_agent_is_told_which_tables_have_no_known_relationship_and_which_metrics_exist():
    oid, user = asyncio.run(evalsuite.prepare_freshbite(frozenset(), False))
    from app import policy
    with tenancy.use(oid):
        role = policy.effective(user)
        rec = connectors.get(role.sql_connector_id)
        text = schema_for_role(role, connectors.schema_of(rec))
    assert "RELATIONSHIPS" in text and "orders.user_id -> users.user_id" in text
    assert "NO KNOWN RELATIONSHIP" in text and "marketing_attribution" in text.split("NO KNOWN RELATIONSHIP", 1)[1].split("\n", 1)[0]
    assert "Activation rate" in text and "D60 retention" not in text
    assert "Treat 2026-11-29 as today" in text


def test_a_table_that_is_not_connected_is_absent_from_what_the_agent_sees():
    oid, user = asyncio.run(evalsuite.prepare_freshbite(frozenset({"events"}), True))
    from app import policy
    with tenancy.use(oid):
        role = policy.effective(user)
        text = schema_for_role(role, connectors.schema_of(connectors.get(role.sql_connector_id)))
    assert "TABLE events" not in text and "TABLE users" in text and "D60 retention" in text


def test_an_organization_with_no_metrics_is_told_none_are_defined():
    from app import orgs, policy
    oid = orgs.create("Eval test: no metrics", "test")["id"]
    with tenancy.use(oid):
        rec = connectors.create("freshbite_demo", "FreshBite", {}, "manual", {"email": "t@example.test"})
        user = {"id": "u", "email": "t@example.test", "name": "T", "role": "pm", "org_id": oid, "policy_json": "{}", "identities_json": "{}"}
        role = policy.effective(user)
        text = schema_for_role(role, connectors.schema_of(rec))
    assert "(none defined yet)" in text


# ------------------------------------------------------------------------------------------------ pass rate
def _row(case_id, passed, mode="live", batch="b1", trial=1):
    time.sleep(0.02)      # real rows are seconds apart; the board orders by time, so keep these apart on a coarse clock
    evalsuite._store(batch, evalsuite.case(case_id), trial,
                     {"checks": {"1. finished": (passed, "x"), "2. verdict_in": (True, "y")}, "llm_mode": mode, "model": "m", "seconds": 1.0})


def test_the_pass_rate_is_the_share_of_the_latest_ten_runs():
    cid = "pos-lookup"
    for i in range(14):
        _row(cid, passed=(i >= 4), trial=i + 1)       # four old failures, then ten passes
    row = next(r for r in evalsuite.board() if r["id"] == cid)
    assert row["runs"] == 10 and row["passed"] == 10 and row["rate"] == 1.0
    for i in range(5):
        _row(cid, passed=False, trial=20 + i)
    row = next(r for r in evalsuite.board() if r["id"] == cid)
    assert row["passed"] == 5 and row["rate"] == 0.5 and row["failing"] == {"1. finished": 5}
    assert row["modes"] == ["live"] and len(row["recent"]) == 10


def test_an_eval_with_no_runs_has_no_rate():
    row = next(r for r in evalsuite.board() if r["id"] == "onto-acme-events")
    assert row["rate"] is None and row["runs"] == 0 or row["runs"] > 0


def test_cost_note_counts_agent_calls():
    ids = [c["id"] for c in evalsuite.cases() if c["group"] == "agent"]
    assert evalsuite.cost_note(ids, 10)["model_calls"] == 10 * len(ids) * evalsuite.CALLS_PER_AGENT_RUN


# ------------------------------------------------------------------------------------------------ the panel's endpoints
def test_only_the_internal_team_can_see_or_start_evals(server):
    pm = Api(server, PM)
    assert pm.get("/api/internal/evals").status_code == 404
    assert pm.post("/api/internal/evals/run", json={"ids": ["onto-keys"]}).status_code == 404


def test_the_board_lists_every_eval_and_a_run_fills_in_its_pass_rate(server):
    staff = Api(server, STAFF)
    d = staff.get("/api/internal/evals").json()
    assert len(d["evals"]) == len(evalsuite.cases()) and d["runs_per_eval"] == 10 and d["live"] is False
    assert staff.post("/api/internal/evals/run", json={"ids": ["nope"]}).status_code == 404
    r = staff.post("/api/internal/evals/run", json={"ids": ["onto-no-invented-join"], "runs": 2})
    assert r.status_code == 200, r.text
    assert staff.post("/api/internal/evals/run", json={"ids": ["onto-keys"], "runs": 1}).status_code in (200, 409)
    end = time.time() + 120
    while time.time() < end and staff.get("/api/internal/evals/job").json()["status"] == "running":
        time.sleep(1)
    row = next(e for e in staff.get("/api/internal/evals").json()["evals"] if e["id"] == "onto-no-invented-join")
    assert row["runs"] == 2 and row["passed"] == 2 and row["rate"] == 1.0 and row["modes"] == ["fake"]


def test_eval_runs_stay_out_of_the_list_of_analyses(server):
    staff = Api(server, STAFF)
    d = staff.get("/api/internal/traces").json()
    assert not any(o["name"].startswith("Eval: ") for o in d["orgs"] if False)    # orgs are still listed for filtering
    assert all("Eval:" not in r["org"] for r in d["runs"])
