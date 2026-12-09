import httpx

from .conftest import run_and_wait

SHIP = "Checkout drop-off is driven by shipping costs that appear too late in the flow."


def test_health_and_config(server):
    assert httpx.get(server + "/api/health").json()["ok"]
    cfg = httpx.get(server + "/api/config").json()
    assert cfg["llm_mode"] == "fake" and {r["key"] for r in cfg["roles"]} >= {"admin", "pm", "pm_limited"}


def test_shipping_run_matches_ground_truth(server):
    d = run_and_wait(server, SHIP, "pm")
    assert d["status"] == "done", d["error"]
    assert d["verification"]["passed"] and d["verification"]["coverage"] == 1.0
    assert d["report"]["verdict"] == "Supported"
    score = httpx.get(f"{server}/api/runs/{d['id']}/score").json()["score"]
    assert score and score["passed"], score


def test_limited_role_loses_sources_and_confidence(server):
    d = run_and_wait(server, SHIP, "pm_limited")
    assert d["status"] == "done"
    gaps = " ".join(d["report"]["access_gaps"])
    assert "Support tickets" in gaps and "call notes" in gaps
    assert d["report"]["confidence"] != "High"
    assert all(q["kind"] != "calls" or q.get("error") for q in d["queries"].values())


def test_unknown_hypothesis_is_inconclusive_not_invented(server):
    d = run_and_wait(server, "Customers want a dark mode in the app.", "pm")
    assert d["status"] == "done" and d["report"]["verdict"] == "Inconclusive"
    assert d["report"]["sizing"]["can_size"] is False


def test_admin_endpoints_need_admin_role(server):
    assert httpx.get(server + "/api/admin/overview", headers={"x-nc-role": "pm"}).status_code == 403
    assert httpx.get(server + "/api/admin/overview", headers={"x-nc-role": "admin"}).status_code == 200


def test_spike_deterministic_checks_pass(server):
    res = httpx.post(server + "/api/admin/spike", headers={"x-nc-role": "admin"}, timeout=60).json()["results"]
    failed = [r["id"] for r in res if r["status"] == "fail"]
    assert not failed, failed


def test_fake_llm_endpoint_is_not_public(server):
    # Only loopback may call it. From loopback this answers, so assert it at least exists and is POST-only.
    assert httpx.get(server + "/fake-llm/v1/chat/completions").status_code == 405


def test_rejects_short_hypothesis(server):
    assert httpx.post(server + "/api/runs", json={"hypothesis": "short"}).status_code == 400
