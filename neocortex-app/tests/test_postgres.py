"""PostgreSQL connector against a real embedded Postgres (pip install pgserver). Skipped if it cannot start.

Proves: connection test, schema reflection, exposure, impersonate mode (SET ROLE + row-level security decide),
mirror mode (grants are read and applied), unmapped users get nothing, and read-only defences."""
import json
import tempfile
from urllib.parse import urlparse

import pytest
from sqlalchemy import create_engine, text

from app import audit, connectors, policy

from .conftest import ADMIN, PM, SAM, Api
from .test_phase1 import ctx_for

pgserver = pytest.importorskip("pgserver")


@pytest.fixture(scope="module")
def pg():
    d = tempfile.mkdtemp(prefix="nc_pg_")
    srv = pgserver.get_server(d, cleanup_mode="stop")
    u = urlparse(srv.get_uri())
    eng = create_engine(f"postgresql+psycopg://postgres@{u.hostname}:{u.port}/postgres", isolation_level="AUTOCOMMIT")
    with eng.connect() as c:
        for stmt in [
            "CREATE ROLE nc_connector LOGIN PASSWORD 'pw-connector-1'",
            "CREATE ROLE analyst_full NOLOGIN", "CREATE ROLE analyst_limited NOLOGIN",
            "GRANT analyst_full, analyst_limited TO nc_connector",
            "CREATE TABLE customers (id int PRIMARY KEY, name text, email text, country text)",
            "CREATE TABLE orders (id int PRIMARY KEY, customer_id int, total numeric, region text)",
            "CREATE TABLE internal_notes (id int PRIMARY KEY, body text)",
            "INSERT INTO customers VALUES (1,'Ann','ann@x.test','US'),(2,'Bo','bo@x.test','DE')",
            "INSERT INTO orders VALUES (1,1,10,'US'),(2,2,20,'EU'),(3,2,30,'EU'),(4,1,40,'US')",
            "INSERT INTO internal_notes VALUES (1,'secret')",
            "GRANT SELECT ON customers, orders, internal_notes TO nc_connector, analyst_full",
            "GRANT SELECT (id, country) ON customers TO analyst_limited",
            "GRANT SELECT ON orders TO analyst_limited",
            "ALTER TABLE orders ENABLE ROW LEVEL SECURITY",
            "CREATE POLICY see_all ON orders FOR SELECT TO nc_connector, analyst_full USING (true)",
            "CREATE POLICY eu_only ON orders FOR SELECT TO analyst_limited USING (region = 'EU')",
        ]:
            c.execute(text(stmt))
    yield {"host": u.hostname, "port": u.port}
    srv.cleanup()


@pytest.fixture()
def pg_connector(admin, pg):
    demo = next(c for c in admin.get("/api/admin/connectors").json()["connectors"] if c["kind"] == "demo_warehouse")
    admin.patch(f"/api/admin/connectors/{demo['id']}", json={"enabled": False})   # make Postgres the primary SQL source
    r = admin.post("/api/admin/connectors", json={
        "kind": "postgres", "name": "Test Postgres", "access_mode": "impersonate",
        "values": {"host": pg["host"], "port": pg["port"], "database": "postgres", "user": "nc_connector",
                   "password": "pw-connector-1", "sslmode": "disable", "schema": "public"}})
    assert r.status_code == 200, r.text
    cid = r.json()["id"]
    sch = admin.get(f"/api/admin/connectors/{cid}/schema").json()["schema"]
    admin.put(f"/api/admin/connectors/{cid}/exposure", json={"exposure": {t: [c["name"] for c in cols] for t, cols in sch.items()}})
    users = {u["email"]: u["id"] for u in admin.get("/api/admin/users").json()["users"]}
    admin.patch(f"/api/admin/users/{users[ADMIN]}", json={"identities": {cid: {"db_role": "analyst_full"}}})
    admin.patch(f"/api/admin/users/{users[PM]}", json={"identities": {cid: {"db_role": "analyst_limited"}}})
    yield cid
    admin.patch(f"/api/admin/users/{users[ADMIN]}", json={"identities": {}})
    admin.patch(f"/api/admin/users/{users[PM]}", json={"identities": {}})
    assert admin.delete(f"/api/admin/connectors/{cid}").status_code == 200
    admin.patch(f"/api/admin/connectors/{demo['id']}", json={"enabled": True})


def q(email, sql):
    return json.loads(__import__("app.tools", fromlist=["do_run_sql"]).do_run_sql(ctx_for(email), sql, "pg test"))


def test_connection_test_and_schema(admin, pg_connector):
    t = admin.post(f"/api/admin/connectors/{pg_connector}/test").json()
    assert t["ok"] is True and "nc_connector" in t["detail"] and t["warnings"] == []
    assert "pw-connector-1" not in json.dumps(t)
    sch = admin.get(f"/api/admin/connectors/{pg_connector}/schema").json()["schema"]
    assert {"customers", "orders", "internal_notes"} <= set(sch)


def test_connection_failure_gives_a_reason(admin, pg):
    r = admin.post("/api/admin/connectors", json={"kind": "postgres", "name": "Bad creds", "values": {
        "host": pg["host"], "port": pg["port"], "database": "postgres", "user": "nc_connector",
        "password": "WRONG-password-1", "sslmode": "disable"} | {"user": "no_such_role"}})
    cid = r.json()["id"]
    try:
        t = admin.post(f"/api/admin/connectors/{cid}/test").json()
        assert t["ok"] is False and "WRONG-password-1" not in json.dumps(t) and t["detail"]
    finally:
        assert admin.delete(f"/api/admin/connectors/{cid}").status_code == 200


def test_impersonate_mode_database_decides_rows(pg_connector):
    full = q(ADMIN, "SELECT COUNT(*) AS n FROM orders")
    from app import appdb as _a
    r = ctx_for(ADMIN).role
    from app import connectors as _c
    assert "rows" in full, (r.notes, sorted(r.tables), r.sql_connector_id, pg_connector, [(x["name"], x["enabled"], x["id"]) for x in _c.list_all()])
    limited = q(PM, "SELECT COUNT(*) AS n FROM orders")
    assert full["rows"][0][0] == 4          # analyst_full sees every row
    assert limited["rows"][0][0] == 2       # analyst_limited: row-level security keeps only the EU rows


def test_source_grants_narrow_tables_and_columns(pg_connector):
    assert "error" in q(PM, "SELECT body FROM internal_notes")         # no grant for analyst_limited
    assert "error" in q(PM, "SELECT email FROM customers")             # no column grant (and hidden by policy)
    assert q(PM, "SELECT country FROM customers")["row_count"] == 2    # granted column works
    assert q(ADMIN, "SELECT body FROM internal_notes")["row_count"] == 1


def test_unmapped_user_gets_nothing(pg_connector):
    c = ctx_for(SAM)
    assert not c.role.sql_allowed and any("not mapped" in n for n in c.role.notes)
    assert "error" in q(SAM, "SELECT COUNT(*) FROM orders")


def test_mirror_mode_applies_grants_but_not_row_security(admin, pg_connector):
    admin.patch(f"/api/admin/connectors/{pg_connector}", json={"access_mode": "mirror"})
    assert "error" in q(PM, "SELECT body FROM internal_notes")         # still narrowed by the mirrored grants
    assert q(PM, "SELECT COUNT(*) AS n FROM orders")["rows"][0][0] == 4  # no SET ROLE, so no RLS (documented difference)
    admin.patch(f"/api/admin/connectors/{pg_connector}", json={"access_mode": "impersonate"})


def test_exposure_is_default_deny_on_postgres(admin, pg_connector):
    sch = admin.get(f"/api/admin/connectors/{pg_connector}/schema").json()["schema"]
    only = {t: [c["name"] for c in cols if not (t == "orders" and c["name"] == "total")] for t, cols in sch.items() if t != "internal_notes"}
    admin.put(f"/api/admin/connectors/{pg_connector}/exposure", json={"exposure": only})
    assert "error" in q(ADMIN, "SELECT total FROM orders")
    assert "error" in q(ADMIN, "SELECT body FROM internal_notes")
    assert "rows" in q(ADMIN, "SELECT region FROM orders LIMIT 1")


def test_database_layer_is_read_only_and_time_limited(pg_connector):
    inst = connectors.instance(connectors.get(pg_connector))
    with pytest.raises(Exception, match="(?i)read-only|permission denied"):
        inst.query("DELETE FROM orders", 10, 5, "analyst_full")        # bypassing the guard still fails
    with pytest.raises(Exception, match="(?i)timeout"):
        inst.query("SELECT pg_sleep(5)", 10, 1, "analyst_full")
    with pytest.raises(Exception):
        inst.query('SELECT 1; SET ROLE postgres', 10, 5, "analyst_full")


def test_db_denials_and_allows_are_audited(pg_connector):
    c = ctx_for(PM)
    json.loads(__import__("app.tools", fromlist=["x"]).do_run_sql(c, "SELECT body FROM internal_notes", "x"))
    json.loads(__import__("app.tools", fromlist=["x"]).do_run_sql(c, "SELECT country FROM customers", "x"))
    assert audit.query(limit=1, action="tool.run_sql", decision="deny", text=c.run.id)["total"] == 1
    assert audit.query(limit=1, action="tool.run_sql", decision="allow", text=c.run.id)["total"] == 1
    tree = policy.preview_tree(policy.effective(c.user))
    assert {t["table"] for t in tree["tables"]} == {"customers", "orders"}


# ------------------------------------------------------------------ several schemas in one warehouse
@pytest.fixture(scope="module")
def sales_schema(pg):
    """A second schema whose `orders` table has the same name as public.orders but different data."""
    eng = create_engine(f"postgresql+psycopg://postgres@{pg['host']}:{pg['port']}/postgres", isolation_level="AUTOCOMMIT")
    with eng.connect() as c:
        for stmt in [
            "CREATE SCHEMA sales",
            "CREATE TABLE sales.orders (id int PRIMARY KEY, customer_id int, total numeric, region text)",
            "INSERT INTO sales.orders VALUES (1,1,1000,'US'),(2,2,2000,'EU')",
            "CREATE TABLE sales.campaigns (id int PRIMARY KEY, name text, spend numeric)",
            "INSERT INTO sales.campaigns VALUES (1,'spring',500)",
            "GRANT USAGE ON SCHEMA sales TO nc_connector, analyst_full, analyst_limited",
            "GRANT SELECT ON sales.orders, sales.campaigns TO nc_connector, analyst_full",
            "GRANT SELECT (id, name) ON sales.campaigns TO analyst_limited",
        ]:
            c.execute(text(stmt))
    yield
    with eng.connect() as c:
        c.execute(text("DROP SCHEMA sales CASCADE"))


def _scope(admin, cid, *pairs):
    return admin.put(f"/api/admin/dictionary/{cid}/scope", json={"tables": [{"schema_name": s, "table": t} for s, t in pairs]})


def test_catalog_lists_every_schema_and_flags_name_clashes(admin, pg_connector, sales_schema):
    d = admin.get(f"/api/admin/dictionary/{pg_connector}?refresh=true").json()
    assert {s["name"] for s in d["schemas"]} >= {"public", "sales"}
    assert next(s for s in d["schemas"] if s["name"] == "public")["home"] is True
    assert d["warehouse"]["home_schema"] == "public"
    sales_orders = next(t for t in d["tables"] if t["schema"] == "sales" and t["name"] == "orders")
    assert sales_orders["in_scope"] is False and sales_orders["name_taken_by"] == "public"


def test_agent_reads_the_chosen_schema_not_the_one_with_the_same_name(admin, pg_connector, sales_schema):
    admin.get(f"/api/admin/dictionary/{pg_connector}?refresh=true")
    r = _scope(admin, pg_connector, ("public", "customers"), ("sales", "orders"), ("sales", "campaigns"))
    assert r.status_code == 200, r.text
    assert r.json()["table_schemas"] == {"orders": "sales", "campaigns": "sales"}
    assert q(ADMIN, "SELECT SUM(total) AS s FROM orders")["rows"][0][0] in (3000, "3000", 3000.0)   # sales.orders, not public.orders (100)
    assert q(ADMIN, "SELECT name FROM campaigns")["rows"] == [["spring"]]
    ep = policy.effective(__import__("app.appdb", fromlist=["x"]).get_one(__import__("app.appdb", fromlist=["x"]).users, email=ADMIN))
    assert ep.schema_of["orders"] == "sales" and ep.schema_of["customers"] == "public" and ep.home_schema == "public"


def test_agents_still_cannot_write_schema_names_themselves(admin, pg_connector, sales_schema):
    _scope(admin, pg_connector, ("public", "customers"), ("sales", "campaigns"))
    assert "Schema-qualified" in q(ADMIN, "SELECT name FROM sales.campaigns")["error"]
    assert "error" in q(ADMIN, "SELECT total FROM sales.orders")


def test_one_table_name_cannot_come_from_two_schemas(admin, pg_connector, sales_schema):
    r = _scope(admin, pg_connector, ("public", "orders"), ("sales", "orders"))
    assert r.status_code == 400 and "one schema only" in r.text.replace("can come from one schema only", "one schema only")


def test_unselected_schema_tables_are_invisible(admin, pg_connector, sales_schema):
    _scope(admin, pg_connector, ("public", "customers"))
    assert "error" in q(ADMIN, "SELECT name FROM campaigns")
    assert "error" in q(ADMIN, "SELECT SUM(total) FROM orders")


def test_source_side_grants_apply_to_the_chosen_schema(admin, pg_connector, sales_schema):
    _scope(admin, pg_connector, ("public", "customers"), ("sales", "campaigns"))
    assert q(PM, "SELECT name FROM campaigns")["rows"] == [["spring"]]
    assert "error" in q(PM, "SELECT spend FROM campaigns")             # analyst_limited may read id, name only


def test_dictionary_text_is_kept_per_schema(admin, pg_connector, sales_schema):
    from app import appdb
    from app.context import schema_for_role
    _scope(admin, pg_connector, ("public", "customers"), ("sales", "campaigns"))
    r = admin.put(f"/api/admin/dictionary/{pg_connector}/tables/sales/campaigns", json={
        "description": "Marketing campaigns and spend.", "status": "Approved",
        "columns": {"spend": {"description": "Spend in USD", "pii": False}}})
    assert r.status_code == 200, r.text
    ep = policy.effective(appdb.get_one(appdb.users, email=ADMIN))
    text_ = schema_for_role(ep, connectors.schema_of(connectors.get(pg_connector), refresh=True))
    assert "TABLE campaigns (schema sales): Marketing campaigns and spend." in text_
    assert "TABLE customers: no description yet" in text_
