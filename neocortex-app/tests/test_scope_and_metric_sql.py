"""Exclusion patterns on the data scope, and the SQL a person writes for a metric."""
import json

import pytest

from app import appdb, connectors, knowledge, policy
from app.context import schema_for_role
from app.metricsql import MetricSQLError, plain
from app.tools import do_run_code, do_run_sql

from .conftest import ADMIN, PM
from .test_phase1 import ctx_for


@pytest.fixture()
def demo(admin):
    """The demo warehouse, with its scope and patterns put back afterwards."""
    rec = next(c for c in admin.get("/api/admin/connectors").json()["connectors"] if c["kind"] == "demo_warehouse")
    yield rec["id"]
    _save(admin, rec["id"], [])


def _view(admin, cid):
    return admin.get(f"/api/admin/dictionary/{cid}").json()


def _save(admin, cid, exclude):
    ticked = [{"schema_name": t["schema"], "table": t["name"],
               "columns": [c["name"] for c in t["columns"] if c["in_scope"]]}
              for t in _view(admin, cid)["tables"] if t["selected"]]
    body = {"tables": ticked} if exclude is None else {"tables": ticked, "exclude": exclude}
    r = admin.put(f"/api/admin/dictionary/{cid}/scope", json=body)
    assert r.status_code == 200, r.text


def _table(view, name):
    return next(t for t in view["tables"] if t["name"] == name)


# ------------------------------------------------------------------ exclusion patterns

def test_excluded_tables_are_unreachable_but_stay_ticked(admin, demo):
    _save(admin, demo, ["ssions$"])
    view = _view(admin, demo)
    t = _table(view, "sessions")
    assert t["selected"] and not t["in_scope"] and t["excluded_by"] == "ssions$"
    assert view["exclude"] == ["ssions$"]

    c = ctx_for(ADMIN)
    assert "sessions" not in c.role.tables
    assert "error" in json.loads(do_run_sql(c, "SELECT COUNT(*) FROM sessions", "excluded"))
    assert "rows" in json.loads(do_run_sql(c, "SELECT COUNT(*) FROM orders", "still there"))
    assert "TABLE sessions" not in schema_for_role(c.role, connectors.schema_of(connectors.get(demo)))

    _save(admin, demo, None)                       # saving the ticks alone keeps the pattern
    assert _view(admin, demo)["exclude"] == ["ssions$"]
    _save(admin, demo, [])
    assert _table(_view(admin, demo), "sessions")["in_scope"]


def test_patterns_match_schema_and_table_and_can_be_previewed(admin, demo):
    home = _table(_view(admin, demo), "orders")["schema"]
    url = f"/api/admin/dictionary/{demo}/exclusions/preview"
    found = admin.post(url, json={"exclude": [f"^{home}\\.ORD"]}).json()["matches"]
    assert [m["table"] for m in found] == ["orders"]
    assert _view(admin, demo)["exclude"] == []     # a preview saves nothing


@pytest.mark.parametrize("bad", ["(", "(a+)+$", "x" * 101])
def test_bad_patterns_are_refused(admin, demo, bad):
    assert admin.post(f"/api/admin/dictionary/{demo}/exclusions/preview", json={"exclude": [bad]}).status_code == 400
    r = admin.put(f"/api/admin/dictionary/{demo}/scope", json={"tables": [], "exclude": [bad]})
    assert r.status_code == 400
    assert any(t["selected"] for t in _view(admin, demo)["tables"])      # the refused save changed nothing


def test_only_admins_change_patterns(pm, demo):
    assert pm.put(f"/api/admin/dictionary/{demo}/scope", json={"tables": [], "exclude": ["x"]}).status_code == 403


# ------------------------------------------------------------------ custom metric SQL

def test_plain_takes_out_the_right_schema_only():
    where = {"sales": "db"}
    q = plain("SELECT s.city, SUM(s.sales) FROM db.sales s WHERE s.is_test = false GROUP BY 1;", "postgres", where)
    assert "db." not in q and "FROM sales AS s" in q
    for bad in ("SELECT 1 FROM other.sales", "SELECT 1 FROM db.missing", "SELECT 1; SELECT 2", "SELEC ("):
        with pytest.raises(MetricSQLError):
            plain(bad, "postgres", where)


@pytest.fixture()
def area(admin):
    a = admin.post("/api/admin/metrics/areas", json={"name": "Custom SQL"}).json()
    yield a["id"]
    for m in next(x for x in admin.get("/api/admin/metrics").json()["areas"] if x["id"] == a["id"])["metrics"]:
        admin.delete(f"/api/admin/metrics/{m['id']}")
    admin.delete(f"/api/admin/metrics/areas/{a['id']}")


def _metric(admin, area, **extra):
    return admin.post("/api/admin/metrics", json={
        "area_id": area, "name": "Orders by status", "definition": "Count of orders for each status.",
        "status": "Approved", **extra})


def test_metric_sql_is_checked_saved_run_and_given_to_the_agent(admin, area):
    home = connectors.home_schema(connectors.get(ctx_for(ADMIN).role.sql_connector_id))
    sql = f"SELECT o.status, COUNT(*) AS orders FROM {home}.orders o GROUP BY 1"
    r = _metric(admin, area, sql=sql)
    assert r.status_code == 200, r.text
    m = r.json()
    assert m["sql"] == sql and m["connector_id"]                    # kept as written

    result = admin.post(f"/api/admin/model/{m['connector_id']}/metrics/{m['id']}/value").json()
    assert result["columns"] == ["status", "orders"] and result["rows"]

    role = ctx_for(PM).role
    text = schema_for_role(role, connectors.schema_of(connectors.get(role.sql_connector_id)))
    assert "Reference SQL" in text and "FROM orders AS o" in text

    cleared = admin.patch(f"/api/admin/metrics/{m['id']}", json={"sql": ""}).json()
    assert cleared["sql"] == "" and cleared["connector_id"] == ""


@pytest.mark.parametrize("sql", ["DELETE FROM orders", "SELECT * FROM no_such_table", "SELECT no_such_column FROM orders",
                                 "SELECT 1; DROP TABLE orders", "SELECT 1 FROM other.orders"])
def test_bad_metric_sql_is_not_saved(admin, area, sql):
    r = _metric(admin, area, sql=sql)
    assert r.status_code == 400, r.text
    assert not [m for m in knowledge.approved_metrics() if m["name"] == "Orders by status"]


def test_an_excluded_table_cannot_be_used_and_hides_the_reference(admin, area, demo):
    m = _metric(admin, area, sql="SELECT COUNT(*) FROM sessions").json()
    _save(admin, demo, ["^sessions$"])
    assert admin.post(f"/api/admin/model/{demo}/metrics/{m['id']}/value").status_code == 400
    role = ctx_for(ADMIN).role
    text = schema_for_role(role, connectors.schema_of(connectors.get(demo)))
    assert "FROM sessions" not in text and "reads data this person cannot see" in text
    r = admin.patch(f"/api/admin/metrics/{m['id']}", json={"caveat": "still editable", "sql": m["sql"]})
    assert r.status_code == 200, r.text            # unchanged SQL is not run again, so other fields can be fixed


def test_changing_sql_sends_an_approved_metric_back_to_draft(admin, area):
    m = _metric(admin, area, sql="SELECT COUNT(*) FROM orders").json()
    changed = knowledge.update_metric(m["id"], {"sql": "SELECT COUNT(*) FROM sessions"}, user_email=ADMIN,
                                      can_approve=False)
    assert changed["status"] == "Draft"


# ------------------------------------------------------------------ the code step

def test_silent_code_says_so_instead_of_looking_like_no_data(admin):
    c = ctx_for(ADMIN)
    quiet = json.loads(do_run_code(c, "query('SELECT COUNT(*) FROM orders', 'count')", ("query",)))
    assert quiet["ok"] and "does not mean there is no data" in quiet["note"]
    loud = json.loads(do_run_code(c, "print(query('SELECT COUNT(*) FROM orders', 'count')['rows'])", ("query",)))
    assert loud["stdout"].strip() and "note" not in loud


# ------------------------------------------------------------------ a warehouse that is down

def test_unreachable_warehouse_removes_that_source_but_not_the_session(admin, monkeypatch):
    def down(rec, refresh=False):
        raise OSError("connection refused")

    monkeypatch.setattr(connectors, "schema_of", down)
    ep = policy.effective(appdb.get_one(appdb.users, email=ADMIN))
    assert not ep.sql_allowed and not ep.tables
    assert any("Warehouse unavailable" in n for n in ep.notes)
    assert "run_analysis" in ep.permissions and ep.actions["run"]
