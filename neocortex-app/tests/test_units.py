import json

import pytest

from app import granola, sandbox, sqlguard
from app.redact import contains_pii, redactor
from app.schemas import verify_report

TABLES = {"customers", "sessions", "events", "orders", "support_tickets"}


@pytest.mark.parametrize("sql", [
    "DROP TABLE customers", "SELECT 1; DELETE FROM orders", "UPDATE orders SET total = 0",
    "WITH x AS (SELECT 1) INSERT INTO orders (id) SELECT 1", "SELECT * FROM public.customers",
    "SELECT pg_sleep(30)", "SELECT * FROM pg_user", "PRAGMA table_info(orders)",
])
def test_guard_rejects(sql):
    with pytest.raises(sqlguard.SQLRejected):
        sqlguard.validate(sql, "sqlite", TABLES)


def test_guard_allows_and_limits():
    g = sqlguard.validate("SELECT event_name, COUNT(*) AS n FROM events GROUP BY 1", "sqlite", TABLES, max_rows=50)
    assert "LIMIT 51" in g.sql.upper() and g.tables == {"events"}


def test_guard_policy_columns_and_tables():
    denied = {"customers": {"email", "name"}}
    for sql in ("SELECT email FROM customers", "SELECT * FROM customers"):
        with pytest.raises(sqlguard.SQLRejected):
            sqlguard.validate(sql, "sqlite", TABLES, denied)
    with pytest.raises(sqlguard.SQLRejected):
        sqlguard.validate("SELECT COUNT(*) FROM support_tickets", "sqlite", TABLES - {"support_tickets"})


def test_guard_masks_every_reference():
    g = sqlguard.validate("SELECT c.email FROM customers c WHERE c.email LIKE 'a%'", "sqlite", TABLES,
                          masked_columns={"customers": {"email": "mask"}})
    assert "'***'" in g.sql and "c.email" not in g.sql


def test_redaction():
    out = redactor.text("mail a.b@example.com, call (415) 555-0132, SSN 123-45-6789, card 4111 1111 1111 1111, ip 10.1.2.3")
    assert not contains_pii(out)
    assert "4111" not in out


def test_granola_fixture_is_redacted():
    res = granola.search_notes(["shipping"], limit=10)
    assert res["notes_matched"] >= 1
    assert not contains_pii(json.dumps(res))


def test_sandbox_ok_and_blocked():
    assert sandbox.run_python("print(2+2)")["ok"]
    assert not sandbox.run_python("import os\nprint(os.getcwd())")["ok"]
    assert not sandbox.run_python("print(open('app/config.py').read())")["ok"]
    assert "Timed out" in (sandbox.run_python("while True: pass", timeout_s=2).get("error") or "")


def test_verifier_catches_wrong_numbers():
    q = {"Q1": {"numbers": [4021.0], "error": None}}
    ok = {"evidence": [{"title": "x", "claims": [{"text": "a", "value": 4021, "query_id": "Q1"}]}], "sizing": {"claims": []}}
    bad = {"evidence": [{"title": "x", "claims": [{"text": "a", "value": 9999, "query_id": "Q1"},
                                                  {"text": "b", "value": 1, "query_id": "Q7"}]}], "sizing": {"claims": []}}
    assert verify_report(ok, q)["passed"]
    v = verify_report(bad, q)
    assert not v["passed"] and len(v["unverified"]) == 2
    # a report with no claims is never "passed"
    assert not verify_report({"evidence": [], "sizing": {"claims": []}}, q)["passed"]
