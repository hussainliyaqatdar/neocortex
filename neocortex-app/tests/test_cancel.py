"""A person can stop a running analysis. It ends as 'Stopped by you', not as a failure, and only its owner (or an admin) may do it."""
import time

from .conftest import Api

SHIP = "Checkout drop-off is driven by shipping costs that appear too late in the flow."
STOPPED = "Stopped by you."


def _wait_end(api: Api, rid: str, timeout: float = 30) -> dict:
    end = time.time() + timeout
    while time.time() < end:
        d = api.get(f"/api/runs/{rid}").json()
        if d["status"] in ("done", "failed"):
            return d
        time.sleep(0.2)
    raise TimeoutError("run did not end")


def test_owner_can_stop_a_run(pm):
    stopped = None
    for _ in range(5):          # the scripted run is quick, so a stop can lose the race; one win is enough
        rid = pm.post("/api/runs", json={"hypothesis": SHIP}).json()["id"]
        if pm.post(f"/api/runs/{rid}/cancel").status_code == 200:
            stopped = rid
            break
        _wait_end(pm, rid)
    assert stopped, "no stop landed in 5 tries"
    d = _wait_end(pm, stopped)
    assert d["status"] == "failed" and d["error"] == STOPPED
    assert not d["report"]
    listed = {x["id"]: x for x in pm.get("/api/runs").json()}
    assert listed[stopped]["stopped"] is True


def test_finished_run_cannot_be_stopped(pm):
    d = pm.run(SHIP)
    assert d["status"] == "done"
    assert pm.post(f"/api/runs/{d['id']}/cancel").status_code == 409


def test_other_people_cannot_stop_my_run(pm, sam):
    rid = pm.post("/api/runs", json={"hypothesis": SHIP}).json()["id"]
    assert sam.post(f"/api/runs/{rid}/cancel").status_code in (403, 404)
    _wait_end(pm, rid)


def test_stop_needs_sign_in(server):
    import httpx
    r = httpx.post(server + "/api/runs/none/cancel", headers={"x-nc-csrf": "1"})
    assert r.status_code == 401
