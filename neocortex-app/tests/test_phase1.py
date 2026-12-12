"""Phase 1 exit gate: negative RBAC tests, plus auth, secrets, masking, exposure and the audit chain."""
import json

import httpx
import pytest
from sqlalchemy import text

from app import appdb, audit, connectors, policy, security
from app.runs import store
from app.tools import ToolCtx, do_run_sql, do_search_call_notes

from .conftest import ADMIN, PM, PW, SAM, Api


def ctx_for(email: str) -> ToolCtx:
    user = appdb.get_one(appdb.users, email=email)
    ep = policy.effective(user)
    return ToolCtx(run=store.create("negative test", ep.key, user["id"]), role=ep, user=user)


def denies_for(run_id: str) -> int:
    return audit.query(limit=1, action="tool.", decision="deny", text=run_id)["total"]


# ------------------------------------------------------------------ authentication

def test_wrong_password_and_missing_csrf(server):
    c = Api(server)
    assert c.post("/api/auth/login", json={"email": PM, "password": "nope-nope-1A"}).status_code == 401
    no_csrf = httpx.post(server + "/api/auth/login", json={"email": PM, "password": PW})
    assert no_csrf.status_code == 403


def test_login_throttle(server):
    c = Api(server)
    codes = [c.post("/api/auth/login", json={"email": "ghost@example.com", "password": "x"}).status_code for _ in range(6)]
    assert codes[:5] == [401] * 5 and codes[5] == 429
    assert Api(server, PM).get("/api/config").status_code == 200   # other users are not affected


def test_setup_is_closed_once_users_exist(server):
    r = Api(server).post("/api/auth/setup", json={"email": "evil@example.com", "name": "x", "password": "Abcdefgh12345"})
    assert r.status_code == 403


def test_logout_ends_session(server):
    c = Api(server, PM)
    assert c.get("/api/me").status_code == 200
    c.post("/api/auth/logout")
    assert c.get("/api/me").status_code == 401


# ------------------------------------------------------------------ permissions by role

@pytest.mark.parametrize("path", ["/api/admin/connectors", "/api/admin/users", "/api/admin/audit",
                                  "/api/admin/dictionary/warehouses", "/api/admin/metrics", "/api/admin/spike"])
def test_pm_cannot_use_admin_api(pm, admin, path):
    assert pm.get(path).status_code == 403
    assert admin.get(path).status_code == 200


def test_denied_admin_access_is_audited(pm):
    pm.get("/api/admin/users")
    assert audit.query(limit=1, action="access.denied", user=PM)["total"] >= 1


def test_reviewer_can_read_but_not_run_or_export(admin, pm, server):
    d = pm.run("Checkout drop-off is driven by shipping costs that appear too late in the flow.")
    r = admin.post("/api/admin/users", json={"email": "rita@example.com", "name": "Rita", "role": "reviewer",
                                              "password": "Reviewer-Pass-99"})
    assert r.status_code == 200, r.text
    rita = Api(server, "rita@example.com", "Reviewer-Pass-99")
    assert rita.get(f"/api/runs/{d['id']}").status_code == 200
    assert rita.post("/api/runs", json={"hypothesis": "Checkout drop-off is caused by shipping."}).status_code == 403
    assert rita.get(f"/api/runs/{d['id']}/export").status_code == 403
    assert pm.get(f"/api/runs/{d['id']}/export").status_code == 200


def test_runs_are_private_to_their_owner(pm, sam, admin):
    d = pm.run("Checkout drop-off is driven by shipping costs that appear too late in the flow.")
    assert sam.get(f"/api/runs/{d['id']}").status_code == 404
    assert admin.get(f"/api/runs/{d['id']}").status_code == 200
    assert d["id"] not in [r["id"] for r in sam.get("/api/runs").json()]


# ------------------------------------------------------------------ negative RBAC suite (FR-R5)

PM_DENIED = [
    "SELECT email FROM customers", "SELECT name FROM customers", "SELECT * FROM customers",
    "SELECT c.email FROM customers c", "SELECT COUNT(*) FROM (SELECT email FROM customers) x",
    "WITH t AS (SELECT email FROM customers) SELECT * FROM t", "SELECT id FROM customers WHERE email LIKE 'a%'",
    "SELECT id FROM customers ORDER BY name", "DROP TABLE orders", "UPDATE orders SET total = 0",
    "DELETE FROM customers", "SELECT 1; SELECT 2", "SELECT * FROM sqlite_master", "SELECT load_extension('x')",
]


@pytest.mark.parametrize("sql", PM_DENIED)
def test_pm_denied_queries_are_blocked_and_logged(server, sql):
    c = ctx_for(PM)
    before = denies_for(c.run.id)
    out = json.loads(do_run_sql(c, sql, "negative"))
    assert "error" in out and "rows" not in out
    assert denies_for(c.run.id) == before + 1


@pytest.mark.parametrize("sql", PM_DENIED)
def test_limited_user_denied_queries_are_blocked_and_logged(server, sql):
    c = ctx_for(SAM)
    before = denies_for(c.run.id)
    out = json.loads(do_run_sql(c, sql, "negative"))
    assert "error" in out and "rows" not in out
    assert denies_for(c.run.id) == before + 1


def test_limited_user_cannot_search_calls(server):
    c = ctx_for(SAM)
    out = json.loads(do_search_call_notes(c, ["shipping"]))
    assert "error" in out and "results" not in out
    assert denies_for(c.run.id) == 1


def test_allowed_queries_still_work_and_are_logged(server):
    c = ctx_for(PM)
    out = json.loads(do_run_sql(c, "SELECT country, COUNT(*) AS n FROM customers GROUP BY country", "ok"))
    assert out["row_count"] > 0
    assert audit.query(limit=1, action="tool.run_sql", decision="allow", text=c.run.id)["total"] == 1


# ------------------------------------------------------------------ field masking (FR-R4)

def test_hash_and_mask_never_return_the_real_value(server, monkeypatch):
    # only role defaults set field modes now; the SQL layer must still enforce them
    monkeypatch.setitem(policy.ROLES["pm"]["policy"], "fields", {"customers.email": "hash", "customers.name": "mask"})
    c = ctx_for(PM)
    out = json.loads(do_run_sql(c, "SELECT email, name FROM customers LIMIT 5", "mask test"))
    assert out["row_count"] == 5
    for email, name in out["rows"]:
        assert "@" not in str(email) and len(str(email)) == 16
        assert name == "***"
    # masking applies inside filters too, so it cannot be used to probe real values
    probe = json.loads(do_run_sql(c, "SELECT COUNT(*) AS n FROM customers WHERE email LIKE '%@%'", "probe"))
    assert probe["rows"][0][0] == 0
    star = json.loads(do_run_sql(c, "SELECT * FROM customers", "star"))
    assert "error" in star


# ------------------------------------------------------------------ exposure, default deny (FR-C3)

def test_unexposed_columns_and_tables_are_unreachable_even_for_admin(admin, server):
    demo = next(c for c in admin.get("/api/admin/connectors").json()["connectors"] if c["kind"] == "demo_warehouse")
    original = demo["exposure"]
    try:
        narrowed = {t: [c for c in cols if not (t == "orders" and c == "total")] for t, cols in original.items() if t != "sessions"}
        assert admin.put(f"/api/admin/connectors/{demo['id']}/exposure", json={"exposure": narrowed}).status_code == 200
        c = ctx_for(ADMIN)
        for sql in ("SELECT total FROM orders", "SELECT * FROM orders", "SELECT COUNT(*) FROM sessions"):
            assert "error" in json.loads(do_run_sql(c, sql, "exposure")), sql
        assert "rows" in json.loads(do_run_sql(c, "SELECT status FROM orders LIMIT 1", "exposure ok"))
    finally:
        admin.put(f"/api/admin/connectors/{demo['id']}/exposure", json={"exposure": original})


# ------------------------------------------------------------------ secrets (FR-C2)

def test_secrets_are_encrypted_and_never_returned(admin):
    key = "gk_live_SUPERSECRET_12345"
    r = admin.post("/api/admin/connectors", json={"kind": "granola", "name": "Granola test", "values": {"api_key": key}})
    assert r.status_code == 200, r.text
    cid = r.json()["id"]
    try:
        assert key not in r.text and r.json()["secrets_set"] == {"api_key": True}
        assert key not in admin.get("/api/admin/connectors").text
        with appdb.engine().connect() as c:
            enc = c.execute(text("SELECT secret_enc FROM connectors WHERE id = :i"), {"i": cid}).scalar()
        assert enc and key not in enc and security.decrypt(enc) and key in security.decrypt(enc)
        assert key not in admin.get("/api/admin/audit/export.csv").text
        admin.patch(f"/api/admin/connectors/{cid}", json={"values": {"api_key": "gk_live_ROTATED_67890"}})
        assert "ROTATED" in security.decrypt(connectors.get(cid)["secret_enc"])
        r = admin.patch(f"/api/admin/connectors/{cid}", json={"clear_secrets": ["api_key"]})
        assert r.json()["secrets_set"] == {}
    finally:
        assert admin.delete(f"/api/admin/connectors/{cid}").status_code == 200


def test_connector_validation_and_test_endpoint(admin):
    bad = admin.post("/api/admin/connectors", json={"kind": "postgres", "name": "pg", "values": {"host": "x"}})
    assert bad.status_code == 400
    unknown = admin.post("/api/admin/connectors", json={"kind": "nope", "name": "x", "values": {}})
    assert unknown.status_code == 400
    meta = admin.post("/api/admin/connectors", json={"kind": "postgres", "name": "meta", "access_mode": "mirror",
                                                    "values": {"host": "169.254.169.254", "database": "d", "user": "u", "password": "p"}})
    assert meta.status_code == 200          # created, but the test must refuse the metadata address
    cid = meta.json()["id"]
    try:
        t = admin.post(f"/api/admin/connectors/{cid}/test").json()
        assert t["ok"] is False and "not allowed" in t["detail"]
        demo = next(c for c in admin.get("/api/admin/connectors").json()["connectors"] if c["kind"] == "demo_warehouse")
        assert admin.post(f"/api/admin/connectors/{demo['id']}/test").json()["ok"] is True
    finally:
        assert admin.delete(f"/api/admin/connectors/{cid}").status_code == 200


def test_unapproved_connector_modes_are_refused(admin):
    r = admin.post("/api/admin/connectors", json={"kind": "granola", "name": "gran", "access_mode": "impersonate", "values": {}})
    assert r.status_code == 400 and "impersonate" in r.text


# ------------------------------------------------------------------ users

def test_user_admin_rules(admin, server):
    assert admin.post("/api/admin/users", json={"email": "weak@example.com", "name": "W", "role": "pm", "password": "short"}).status_code == 400
    r = admin.post("/api/admin/users", json={"email": "temp@example.com", "name": "Temp", "role": "pm", "password": "Temp-Passw0rd-1"})
    uid = r.json()["id"]
    temp = Api(server, "temp@example.com", "Temp-Passw0rd-1")
    assert temp.get("/api/me").status_code == 200
    admin.patch(f"/api/admin/users/{uid}", json={"status": "disabled"})
    assert temp.get("/api/me").status_code == 401                      # session ended at once
    assert Api(server).post("/api/auth/login", json={"email": "temp@example.com", "password": "Temp-Passw0rd-1"}).status_code == 401
    alex = next(u for u in admin.get("/api/admin/users").json()["users"] if u["email"] == ADMIN)
    assert admin.patch(f"/api/admin/users/{alex['id']}", json={"status": "disabled"}).status_code == 400
    assert admin.patch(f"/api/admin/users/{alex['id']}", json={"role": "pm"}).status_code == 400   # last admin


def test_policy_validation_rejects_bad_input(admin):
    uid = next(u["id"] for u in admin.get("/api/admin/users").json()["users"] if u["email"] == PM)
    assert admin.patch(f"/api/admin/users/{uid}", json={"policy": {"actions": "everything"}}).status_code == 400


def test_there_is_no_per_user_field_control(admin):
    """Column access comes from the database privileges. A per-user field setting is neither stored nor enforced."""
    users = {u["email"]: u["id"] for u in admin.get("/api/admin/users").json()["users"]}
    r = admin.patch(f"/api/admin/users/{users[PM]}", json={"policy": {"fields": {"customers.email": "show"}}})
    assert r.status_code == 200 and "fields" not in r.json()["policy"]
    tree = admin.get(f"/api/admin/users/{users[PM]}/preview").json()
    cust = next(t for t in tree["tables"] if t["table"] == "customers")
    assert {c["name"]: c["access"] for c in cust["columns"]}["email"] == "deny"      # the role default still hides it
    stored = {"role": "pm", "id": "x", "email": "x@y.z", "name": "X", "policy_json": '{"fields": {"customers.email": "show"}}'}
    assert "email" in policy.effective(stored).denied_columns["customers"]           # an old stored override is ignored


def test_view_as_user_shows_effective_access(admin):
    users = {u["email"]: u["id"] for u in admin.get("/api/admin/users").json()["users"]}
    tree = admin.get(f"/api/admin/users/{users[SAM]}/preview").json()
    names = {t["table"] for t in tree["tables"]}
    assert {"orders", "support_tickets"} <= names and tree["sources"]["calls"] is False
    cust = next(t for t in tree["tables"] if t["table"] == "customers")
    assert {c["name"]: c["access"] for c in cust["columns"]}["email"] == "deny"


# ------------------------------------------------------------------ audit log (FR-R8)

def test_audit_records_agent_and_user(pm):
    pm.run("Checkout drop-off is driven by shipping costs that appear too late in the flow.")
    rows = audit.query(limit=50, action="tool.run_sql", user=PM)["items"]
    assert rows and all(r["agent_id"] == "neocortex-analyst" and r["user_email"] == PM for r in rows)


def test_audit_chain_is_valid_then_detects_tampering(admin):
    assert admin.get("/api/admin/audit/verify").json()["ok"] is True
    with appdb.engine().begin() as c:
        seq = c.execute(text("SELECT seq FROM audit_log WHERE action = 'auth.login' ORDER BY seq LIMIT 1")).scalar()
        c.execute(text("UPDATE audit_log SET user_email = 'someone.else@example.com' WHERE seq = :s"), {"s": seq})
    res = admin.get("/api/admin/audit/verify").json()
    assert res["ok"] is False and res["broken_at"] == seq


def test_there_is_no_per_user_table_control(admin):
    """Table access comes from the database grants. A table limit is neither stored nor enforced here."""
    users = {u["email"]: u["id"] for u in admin.get("/api/admin/users").json()["users"]}
    r = admin.patch(f"/api/admin/users/{users[PM]}", json={"policy": {"datasets": {"orders": False}}})
    assert r.status_code == 200 and "datasets" not in r.json()["policy"]
    tree = admin.get(f"/api/admin/users/{users[PM]}/preview").json()
    assert "orders" in {t["table"] for t in tree["tables"]}
    assert all("datasets" not in role["policy"] for role in admin.get("/api/admin/users").json()["roles"])
