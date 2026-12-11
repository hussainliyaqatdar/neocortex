"""Data dictionary (per warehouse, schema and table), scope, and metric definitions by business area."""
import pytest

from app import connectors, knowledge, policy
from app.context import schema_for_role

from .conftest import ADMIN, PM, Api


@pytest.fixture(scope="module")
def demo_id(admin):
    return next(c["id"] for c in admin.get("/api/admin/connectors").json()["connectors"] if c["kind"] == "demo_warehouse")


def _user(email):
    from app import appdb
    return appdb.get_one(appdb.users, email=email)


def _schema_text(email):
    ep = policy.effective(_user(email))
    rec = connectors.get(ep.sql_connector_id)
    return schema_for_role(ep, connectors.schema_of(rec, refresh=True))


@pytest.fixture()
def restore_demo(admin, demo_id):
    yield
    full = [{"schema_name": t["schema"], "table": t["name"], "columns": None}
            for t in admin.get(f"/api/admin/dictionary/{demo_id}").json()["tables"]]
    assert admin.put(f"/api/admin/dictionary/{demo_id}/scope", json={"tables": full}).status_code == 200


# ------------------------------------------------------------------ permissions
@pytest.mark.parametrize("method,path,body", [
    ("get", "/api/admin/dictionary/warehouses", None), ("get", "/api/admin/metrics", None),
    ("post", "/api/admin/metrics/areas", {"name": "Growth"}),
    ("post", "/api/admin/metrics", {"area_id": "x", "name": "Metric", "definition": "Counts things."}),
    ("put", "/api/admin/dictionary/x/scope", {"tables": []}),
    ("post", "/api/admin/connectors/x/primary", None),
])
def test_pm_cannot_touch_the_context_layer(pm, method, path, body):
    r = getattr(pm, method)(path, **({"json": body} if body is not None else {}))
    assert r.status_code == 403


def test_steward_can_edit_the_dictionary_but_not_change_scope(admin, demo_id):
    u = admin.post("/api/admin/users", json={"email": "stew@demo.neocortex", "name": "Stew", "role": "steward",
                                              "password": "Test-Passw0rd-xyz"})
    assert u.status_code == 200, u.text
    try:
        st = Api(admin.base_url.__str__().rstrip("/"), "stew@demo.neocortex")
        d = st.get(f"/api/admin/dictionary/{demo_id}")
        assert d.status_code == 200 and d.json()["can_scope"] is False
        assert st.put(f"/api/admin/dictionary/{demo_id}/scope", json={"tables": []}).status_code == 403
        assert st.get("/api/admin/metrics").json()["can_approve"] is True
    finally:
        assert admin.patch(f"/api/admin/users/{u.json()['id']}", json={"status": "disabled"}).status_code == 200


# ------------------------------------------------------------------ warehouses, schemas, tables
def test_warehouse_list_and_catalog(admin, demo_id):
    w = admin.get("/api/admin/dictionary/warehouses").json()["warehouses"]
    demo = next(x for x in w if x["id"] == demo_id)
    assert demo["home_schema"] == "main" and demo["synthetic"] and demo["tables_in_scope"] == 5
    d = admin.get(f"/api/admin/dictionary/{demo_id}").json()
    assert [s["name"] for s in d["schemas"]] == ["main"]
    assert {t["name"] for t in d["tables"]} == {"customers", "sessions", "events", "orders", "support_tickets"}
    orders = next(t for t in d["tables"] if t["name"] == "orders")
    assert orders["in_scope"] and orders["status"] == "Approved" and "completed order" in orders["description"]
    assert any(c["name"] == "cancel_reason" and c["description"] for c in orders["columns"])


def test_saving_a_description_reaches_the_agent_and_draft_hides_the_table(admin, demo_id):
    url = f"/api/admin/dictionary/{demo_id}/tables/main/orders"
    cols = {"total": {"description": "Order value in US dollars, tax included.", "pii": False}}
    assert admin.put(url, json={"description": "Completed orders. Test wording.", "status": "Approved", "columns": cols}).status_code == 200
    text = _schema_text(PM)
    assert "Completed orders. Test wording." in text and "tax included" in text
    # A draft table is hidden from agents until approved.
    assert admin.put(url, json={"description": "Completed orders. Test wording.", "status": "Draft", "columns": cols}).status_code == 200
    assert "TABLE orders" not in _schema_text(PM)
    assert admin.put(url, json={"description": "One row per completed order.", "status": "Approved", "columns": {}}).status_code == 200
    assert "TABLE orders: One row per completed order." in _schema_text(PM)


def test_unknown_table_or_column_is_refused(admin, demo_id):
    assert admin.put(f"/api/admin/dictionary/{demo_id}/tables/main/nope", json={"description": "x"}).status_code == 404
    r = admin.put(f"/api/admin/dictionary/{demo_id}/tables/main/orders", json={"columns": {"ghost": {"description": "x"}}})
    assert r.status_code == 400 and "ghost" in r.text


def test_scope_is_default_deny_and_applies_to_agents(admin, pm, demo_id, restore_demo):
    r = admin.put(f"/api/admin/dictionary/{demo_id}/scope", json={"tables": [
        {"schema_name": "main", "table": "customers", "columns": ["id", "country"]},
        {"schema_name": "main", "table": "orders", "columns": None}]})
    assert r.status_code == 200, r.text
    ep = policy.effective(_user(PM))
    assert ep.tables == frozenset({"customers", "orders"})
    assert ep.denied_columns["customers"] >= {"name", "email", "signup_date"}
    assert "events" not in _schema_text(PM)
    d = admin.get(f"/api/admin/dictionary/{demo_id}").json()
    cust = next(t for t in d["tables"] if t["name"] == "customers")
    assert cust["in_scope"] and [c["name"] for c in cust["columns"] if c["in_scope"]] == ["id", "country"]
    assert not next(t for t in d["tables"] if t["name"] == "events")["in_scope"]


def test_scope_rejects_unknown_tables_and_other_schemas(admin, demo_id, restore_demo):
    r = admin.put(f"/api/admin/dictionary/{demo_id}/scope", json={"tables": [{"schema_name": "secret", "table": "orders"}]})
    assert r.status_code == 400 and "Unknown table" in r.text
    r = admin.put(f"/api/admin/dictionary/{demo_id}/scope", json={"tables": [{"schema_name": "main", "table": "orders", "columns": ["nope"]}]})
    assert r.status_code == 400


def test_scope_change_is_audited(admin, demo_id, restore_demo):
    from app import audit
    admin.put(f"/api/admin/dictionary/{demo_id}/scope", json={"tables": [{"schema_name": "main", "table": "orders"}]})
    assert audit.query(limit=1, action="connector.scope", user=ADMIN)["total"] >= 1


# ------------------------------------------------------------------ metric definitions by business area
def test_seeded_areas_and_metrics(admin):
    areas = {a["name"]: a for a in admin.get("/api/admin/metrics").json()["areas"]}
    assert {"Product", "Finance"} <= set(areas)
    assert {m["name"] for m in areas["Product"]["metrics"]} >= {"checkout_conversion", "shipping_step_abandonment"}
    assert all(m["status"] == "Approved" for m in areas["Product"]["metrics"])


def test_add_area_then_metric_then_approve_reaches_the_agent(admin):
    a = admin.post("/api/admin/metrics/areas", json={"name": "Customer Support", "description": "Tickets and CSAT"})
    assert a.status_code == 200, a.text
    aid = a.json()["id"]
    assert admin.post("/api/admin/metrics/areas", json={"name": "customer support"}).status_code == 400   # unique, any case
    m = admin.post("/api/admin/metrics", json={"area_id": aid, "name": "CSAT", "status": "Draft",
                                               "definition": "Average of support_tickets.csat over solved tickets.", "owner": "Support lead", "grain": "ticket"})
    assert m.status_code == 200, m.text
    mid = m.json()["id"]
    assert "CSAT" not in _schema_text(PM)                              # drafts never reach the agent
    assert admin.patch(f"/api/admin/metrics/{mid}", json={"status": "Approved"}).status_code == 200
    assert "CSAT (Customer Support): Average of support_tickets.csat" in _schema_text(PM)
    # unique across areas
    other = admin.post("/api/admin/metrics/areas", json={"name": "Operations"}).json()["id"]
    assert admin.post("/api/admin/metrics", json={"area_id": other, "name": "csat", "definition": "Something else entirely."}).status_code == 400
    # move to another area, areas with metrics cannot be deleted
    assert admin.patch(f"/api/admin/metrics/{mid}", json={"area_id": other}).json()["area_id"] == other
    assert admin.delete(f"/api/admin/metrics/areas/{other}").status_code == 400
    assert admin.delete(f"/api/admin/metrics/{mid}").status_code == 200
    assert admin.delete(f"/api/admin/metrics/areas/{other}").status_code == 200
    assert admin.delete(f"/api/admin/metrics/areas/{aid}").status_code == 200
    assert "CSAT" not in _schema_text(PM)


def test_metric_validation(admin):
    aid = admin.post("/api/admin/metrics/areas", json={"name": "Validation area"}).json()["id"]
    try:
        assert admin.post("/api/admin/metrics", json={"area_id": aid, "name": "x", "definition": "Long enough definition."}).status_code == 400
        assert admin.post("/api/admin/metrics", json={"area_id": aid, "name": "Valid name", "definition": "no"}).status_code == 400
        assert admin.post("/api/admin/metrics", json={"area_id": "missing", "name": "Valid name", "definition": "Long enough definition."}).status_code == 400
        assert admin.post("/api/admin/metrics", json={"area_id": aid, "name": "Valid name", "status": "Maybe", "definition": "Long enough definition."}).status_code == 400
    finally:
        admin.delete(f"/api/admin/metrics/areas/{aid}")


def test_without_approve_permission_new_metrics_are_drafts_and_edits_need_reapproval():
    a = knowledge.create_area("Unit area", "", "t@x")
    try:
        with pytest.raises(knowledge.KnowledgeError, match="approve"):
            knowledge.create_metric(a["id"], {"name": "Unit metric", "definition": "Counts the units.", "status": "Approved"},
                                    user_email="t@x", can_approve=False)
        m = knowledge.create_metric(a["id"], {"name": "Unit metric", "definition": "Counts the units.", "status": "Approved"},
                                    user_email="t@x", can_approve=True)
        assert m["status"] == "Approved"
        same = knowledge.update_metric(m["id"], {"owner": "New owner"}, user_email="t@x", can_approve=False)
        assert same["status"] == "Approved"                              # owner is not wording
        edited = knowledge.update_metric(m["id"], {"definition": "Counts the units, excluding returns."}, user_email="t@x", can_approve=False)
        assert edited["status"] == "Draft"                               # new wording needs a fresh approval
        with pytest.raises(knowledge.KnowledgeError, match="approve"):
            knowledge.update_metric(m["id"], {"status": "Approved"}, user_email="t@x", can_approve=False)
    finally:
        for mm in appdb_metrics(a["id"]):
            knowledge.delete_metric(mm["id"])
        knowledge.delete_area(a["id"])


def appdb_metrics(aid):
    from app import appdb
    return appdb.get_all(appdb.metrics_table, area_id=aid)


def test_primary_warehouse_choice(admin, demo_id):
    r = admin.post(f"/api/admin/connectors/{demo_id}/primary")
    assert r.status_code == 200 and r.json()["primary"] is True
    assert admin.post("/api/admin/connectors/nope/primary").status_code == 400
