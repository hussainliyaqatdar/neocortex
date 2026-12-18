import httpx

from .conftest import Api

SHIP = "Checkout drop-off is driven by shipping costs that appear too late in the flow."


def test_health_and_auth_required(server):
    assert httpx.get(server + "/api/health").json()["ok"]
    ping = httpx.head(server + "/api/health")
    assert ping.status_code == 200 and ping.content == b""
    assert httpx.get(server + "/api/config").status_code == 401
    assert httpx.get(server + "/api/runs").status_code == 401


def test_config(pm):
    cfg = pm.get("/api/config").json()
    assert cfg["llm_mode"] == "fake" and cfg["user"]["role"] == "pm"


def test_shipping_run_matches_ground_truth(pm, staff):
    d = pm.run(SHIP)
    assert d["status"] == "done", d["error"]
    assert d["verification"]["passed"] and d["verification"]["coverage"] == 1.0
    assert d["report"]["verdict"] == "Supported"
    score = staff.get(f"/api/internal/traces/{d['id']}/score").json()["score"]
    assert score and score["passed"], score


def test_limited_user_loses_sources_and_confidence(sam):
    d = sam.run(SHIP)
    assert d["status"] == "done"
    gaps = " ".join(d["report"]["access_gaps"])
    assert "call notes" in gaps and "Support tickets" not in gaps    # tables are governed by the database, not per user here
    assert d["report"]["confidence"] != "High"
    assert all(q["kind"] != "calls" or q.get("error") for q in d["queries"].values())


def test_unknown_hypothesis_is_inconclusive_not_invented(pm):
    d = pm.run("Customers want a dark mode in the app.")
    assert d["status"] == "done" and d["report"]["verdict"] == "Inconclusive"
    assert d["report"]["sizing"]["can_size"] is False


def test_spike_deterministic_checks_pass(staff):
    res = staff.post("/api/internal/spike").json()["results"]
    failed = [r["id"] for r in res if r["status"] == "fail"]
    assert not failed, failed


def test_fake_llm_endpoint_is_post_only(server):
    assert httpx.get(server + "/fake-llm/v1/chat/completions").status_code == 405


def test_rejects_short_hypothesis(pm):
    assert pm.post("/api/runs", json={"hypothesis": "short"}).status_code == 400
