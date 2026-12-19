"""Version 1 is about analysing the databases a company connects: the model's name stays internal, evals use Nemotron,
the Analysis page lets people pick a warehouse, and its starter questions come from that warehouse."""
import time

import pytest


@pytest.fixture(scope="module")
def second_warehouse(admin):
    r = admin.post("/api/admin/connectors", json={"kind": "freshbite_demo", "name": "FreshBite second", "values": {}})
    assert r.status_code == 200, r.text
    yield r.json()
    admin.delete(f"/api/admin/connectors/{r.json()['id']}")


# ---------------------------------------------------------------- the model's name is internal
def test_only_staff_see_which_model_answers(admin, pm, staff):
    assert admin.get("/api/config").json()["model"] == ""
    assert pm.get("/api/config").json()["model"] == ""
    assert staff.get("/api/config").json()["model"] != ""


def test_runs_do_not_carry_the_model_name(pm):
    d = pm.run("Checkout drop-off is driven by shipping costs that appear too late in the flow.")
    assert d["status"] == "done"
    assert "model" not in d
    assert not any("model" in e for e in d["events"])


# ---------------------------------------------------------------- evals use NVIDIA Nemotron
def test_evals_use_nemotron_whatever_the_product_uses():
    from app import llm
    from app.config import settings
    keep = settings.eval_api_key, settings.llm_provider, settings.llm_mode_setting
    object.__setattr__(settings, "llm_mode_setting", "auto")        # the suite runs scripted; a real run is not
    object.__setattr__(settings, "eval_api_key", "test-key")          # a key is present, the product itself is on another provider
    object.__setattr__(settings, "llm_provider", "gemini")
    try:
        assert settings.active_provider == "gemini"
        with llm.for_evals():
            assert settings.evals_active and settings.llm_mode == "live"
            assert settings.active_provider == "nvidia"
            assert settings.active_model == settings.eval_model
            assert "nemotron" in settings.eval_model.lower() or settings.eval_model != settings.llm_model
            assert llm.model_name() == settings.eval_model
            assert llm.make_settings().extra_body == {"chat_template_kwargs": {"enable_thinking": False}}
        assert not settings.evals_active and settings.active_provider == "gemini"
    finally:
        object.__setattr__(settings, "eval_api_key", keep[0])
        object.__setattr__(settings, "llm_provider", keep[1])
        object.__setattr__(settings, "llm_mode_setting", keep[2])


def test_evals_stay_scripted_without_an_nvidia_key():
    from app import llm
    from app.config import settings
    assert not settings.eval_api_key
    with llm.for_evals():
        assert not settings.evals_active and settings.llm_mode == "fake"


# ---------------------------------------------------------------- pick the warehouse
def test_the_picker_lists_ready_warehouses_with_starters(pm, second_warehouse):
    d = pm.get("/api/warehouses").json()
    ids = [w["id"] for w in d["warehouses"]]
    assert d["default"] == ids[0] and second_warehouse["id"] in ids
    for w in d["warehouses"]:
        assert w["ready"] and w["suggestions"], w["name"]
        assert all(s["tag"] and len(s["text"]) >= 10 for s in w["suggestions"])    # long enough to pass the input check
    # each warehouse gets questions of its own
    by = {w["id"]: [s["text"] for s in w["suggestions"]] for w in d["warehouses"]}
    assert by[ids[0]] != by[second_warehouse["id"]]


def test_a_run_reads_the_warehouse_that_was_picked(pm, second_warehouse):
    wid = second_warehouse["id"]
    r = pm.post("/api/runs", json={"hypothesis": "How are the tables in this warehouse related?", "warehouse_id": wid})
    assert r.status_code == 200, r.text
    end = time.time() + 60
    while time.time() < end:
        d = pm.get(f"/api/runs/{r.json()['id']}").json()
        if d["status"] in ("done", "failed"):
            break
        time.sleep(0.4)
    assert d["warehouse_name"] == "FreshBite second"


def test_the_picked_warehouse_decides_the_tables_a_person_can_reach(second_warehouse):
    from app import appdb, connectors, policy
    user = appdb.get_one(appdb.users, email="maya@demo.neocortex")
    assert policy.effective(user).sql_connector_id != second_warehouse["id"]
    ep = policy.effective(user, second_warehouse["id"])
    assert ep.sql_connector_id == second_warehouse["id"]
    assert ep.tables <= set(connectors.exposure_of(connectors.get(second_warehouse["id"])))


@pytest.mark.parametrize("bad", ["nope", "../../etc/passwd", "x" * 400])
def test_an_unknown_warehouse_is_refused(pm, bad):
    r = pm.post("/api/runs", json={"hypothesis": "Checkout drop-off is driven by shipping costs.", "warehouse_id": bad})
    assert r.status_code == 400


def test_a_disabled_warehouse_is_not_offered_or_accepted(admin, pm, second_warehouse):
    wid = second_warehouse["id"]
    assert admin.patch(f"/api/admin/connectors/{wid}", json={"enabled": False}).status_code == 200
    try:
        assert wid not in [w["id"] for w in pm.get("/api/warehouses").json()["warehouses"]]
        r = pm.post("/api/runs", json={"hypothesis": "Checkout drop-off is driven by shipping costs.", "warehouse_id": wid})
        assert r.status_code == 400
    finally:
        admin.patch(f"/api/admin/connectors/{wid}", json={"enabled": True})


# ---------------------------------------------------------------- questions written from a warehouse
def test_starter_wording():
    from app import starters
    assert starters._many("people") == "people" and starters._many("claim") == "claims" and starters._many("orders") == "orders"
    assert starters._many("geographic_location") == "geographic locations"
    assert starters._says("order total", "orders") and not starters._says("amount", "payments")


def test_questions_are_built_from_the_model_when_it_exists(admin, second_warehouse):
    from app import connectors, starters
    rec = connectors.get(second_warehouse["id"])
    assert starters.generated(rec) == []                     # nothing inferred yet, so nothing to base them on
    assert starters.for_warehouse(rec, True), "before a model exists the page still offers questions"
    r = admin.post(f"/api/admin/model/{second_warehouse['id']}/infer")
    assert r.status_code == 200, r.text
    end = time.time() + 120
    run = {}
    while time.time() < end:
        run = admin.get(f"/api/admin/model/{second_warehouse['id']}").json()["run"] or {}
        if run.get("status") not in (None, "running"):
            break
        time.sleep(0.3)
    assert run.get("status") == "done", run
    made = starters.generated(rec)
    assert len(made) >= 4
    shown = starters.for_warehouse(rec, True)
    assert 3 <= len(shown) <= starters.LIMIT
    assert len({s["text"] for s in shown}) == len(shown)
    assert {"Trend", "Breakdown"} <= {s["tag"] for s in made}


# ---------------------------------------------------------------- copy the invitation link by hand
def test_an_admin_can_copy_the_link_of_a_pending_invitation(server, admin, pm):
    from .conftest import Api
    u = admin.post("/api/admin/users", json={"email": "copy.me@example.com", "name": "Copy Me", "role": "pm"}).json()
    r = admin.post(f"/api/admin/users/{u['id']}/invite-link")
    assert r.status_code == 200 and "/set-password#token=" in r.json()["link"]
    token = r.json()["link"].split("token=")[1]
    web = Api(server)
    assert web.post("/api/auth/link", json={"token": token}).json()["purpose"] == "invite"
    again = admin.post(f"/api/admin/users/{u['id']}/invite-link").json()["link"]
    assert again != r.json()["link"]                                           # a new link replaces the old one
    assert web.post("/api/auth/link", json={"token": token}).status_code == 400
    assert pm.post(f"/api/admin/users/{u['id']}/invite-link").status_code == 403   # needs permission to manage users


def test_no_link_is_handed_out_for_a_live_account(admin, pm):
    me = next(x for x in admin.get("/api/admin/users").json()["users"] if x["email"] == "maya@demo.neocortex")
    assert admin.post(f"/api/admin/users/{me['id']}/invite-link").status_code == 400
    assert admin.post("/api/admin/users/not-a-user/invite-link").status_code == 404
