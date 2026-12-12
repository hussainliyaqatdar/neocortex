"""Drafting column descriptions from an export of a table: recognising the table, the 100 row limit, and the
rule that rows and personal data never reach the model."""
import asyncio
import json
import types

import pytest

from app import connectors, documents, drafting, tablesample
from app.connectors.base import Connector

CAT = {"main": {
    "orders": [{"name": n, "type": "TEXT"} for n in ("order_id", "status", "total", "buyer_email", "placed_at")],
    "refunds": [{"name": n, "type": "TEXT"} for n in ("order_id", "status", "amount")],
}}
HEADER = ["order_id", "status", "total", "buyer_email", "placed_at"]


def rows(n, start=1):
    return [[str(i), "paid" if i % 3 else "refunded", f"{i * 1.5:.2f}", f"person{i}@example.com", "2026-03-04"]
            for i in range(start, start + n)]


def test_headers_are_matched_to_the_tables_they_could_come_from():
    fits = lambda header: tablesample.fits([header] + rows(3), CAT)
    assert fits(HEADER) == {("main", "orders"): 5}
    assert fits(["Order ID", "Status", "Total", "Buyer Email"]) == {("main", "orders"): 4}
    assert fits(["table", "column", "description"]) == {}
    assert fits(["order_id", "status"]) == {("main", "orders"): 2, ("main", "refunds"): 2}


def test_only_the_first_hundred_rows_are_summarised():
    late = [["999999", "disputed", "77777.00", "z@example.com", "2031-01-01"]] * 5
    s = tablesample.summarise("main", "orders", [HEADER] + rows(100) + late, CAT["main"]["orders"])
    assert s.rows == 100
    assert "disputed" not in s.summary and "77777" not in s.summary and "2031" not in s.summary
    assert "values include: paid; refunded" in s.summary and "range 1.50 to 150.00" in s.summary


def test_personal_values_and_one_off_values_stay_out_of_the_summary():
    cols = [{"name": n, "type": "TEXT"} for n in ("buyer_email", "contact", "note", "region", "account_name")]
    body = [[f"p{i}@example.com", f"+1 415 555 01{i:02d}", f"private remark {i}", "north" if i else "onlyonce", "Acme Ltd"]
            for i in range(20)]
    s = tablesample.summarise("main", "t", [[c["name"] for c in cols]] + body, cols)
    for leaked in ("@example.com", "415 555", "private remark", "onlyonce", "Acme"):
        assert leaked not in s.summary
    assert s.pii == {"buyer_email", "contact"} and "values include: north" in s.summary


def test_data_that_matches_no_table_is_told_apart_from_a_dictionary():
    assert tablesample.looks_like_data([["a", "b"]] + [[f"x{i}", str(i * 7)] for i in range(10)])
    assert not tablesample.looks_like_data([["Label", "Meaning"]] + [[f"thing {i}", "words"] for i in range(10)])
    assert not tablesample.looks_like_data([["#", "Meaning"]] + [[str(i), "words"] for i in range(1, 11)])


def csv_doc(header, body, name="export.csv"):
    return documents.read(name, "\n".join(",".join(r) for r in [header] + body).encode())


REC, USER = {"id": "c", "access_mode": "manual"}, {"id": "u", "email": "steward@example.com"}


@pytest.fixture()
def model(monkeypatch):
    """A stand-in model that records what it was sent. Saving is skipped: these tests are about what is drafted."""
    sent, saved = [], []

    async def ask(instructions, doc, output_type, user_id, kind):
        sent.append(instructions + doc.text)
        return [drafting.DictionaryDraft(tables=[drafting.TableDraft(table="orders", description="One row per order.", columns=[
            drafting.ColumnDraft(name="status", description="Where the order stands."),
            drafting.ColumnDraft(name="made_up", description="Not real.")])])]

    def finish(rec, cat, schema, table, drafts, doc, size, user, notes):
        saved.extend(drafts)
        return {"notes": notes}

    monkeypatch.setattr(drafting, "_ask_model", ask)
    monkeypatch.setattr(drafting, "_finish", finish)
    monkeypatch.setattr(drafting, "settings", types.SimpleNamespace(llm_mode="live", sql_timeout_s=5))
    monkeypatch.setattr(drafting.connectors, "cloud_ok", lambda rec: True)
    return types.SimpleNamespace(sent=sent, saved=saved)


def upload(doc, table="orders"):
    return asyncio.run(drafting.draft_table(REC, CAT, "main", table, doc, 1, USER))


def test_the_model_gets_a_summary_and_never_the_rows(model):
    out = upload(csv_doc(HEADER, rows(500)))
    assert "@example.com" not in model.sent[0] and "person1" not in model.sent[0] and "\n1," not in model.sent[0]
    [t] = model.saved
    assert t.description == "One row per order."
    by_name = {c.name: c for c in t.columns}
    assert set(by_name) == set(HEADER)                                   # nothing the model invented
    assert by_name["status"].description == "Where the order stands." and by_name["buyer_email"].pii
    assert "Used the first 100 rows." in out["notes"]


def test_a_json_list_of_records_is_read_the_same_way(model):
    records = [dict(zip(HEADER, r)) for r in rows(5)]
    upload(documents.read("orders.json", json.dumps(records).encode()))
    assert model.saved[0].table == "orders" and "@example.com" not in model.sent[0]


@pytest.mark.parametrize("header,body,table,why", [
    (["sku", "qty"], [[f"s{i}", str(i * 3)] for i in range(20)], "orders", "nothing was sent to the model"),
    (HEADER, rows(20), "refunds", "data from orders, not refunds"),
])
def test_data_from_somewhere_else_never_reaches_the_model(model, header, body, table, why):
    with pytest.raises(drafting.DraftError, match=why):
        upload(csv_doc(header, body), table)
    assert not model.sent


def test_an_unapproved_warehouse_sends_nothing(model, monkeypatch):
    monkeypatch.setattr(drafting.connectors, "cloud_ok", lambda rec: False)
    with pytest.raises(drafting.DraftError, match="not approved"):
        upload(csv_doc(HEADER, rows(5)))
    with pytest.raises(drafting.DraftError, match="not approved"):
        asyncio.run(drafting.draft_from_sample(REC, CAT, "main", "orders", USER))
    assert not model.sent


# ------------------------------------------------------------------ sampling the warehouse
def test_a_sample_is_read_with_a_select_query_and_capped(server, model):
    rec = next(r for r in connectors.list_all() if r["kind"] == "demo_warehouse")
    cat = connectors.catalog_of(rec)
    out = asyncio.run(drafting.draft_from_sample(rec, cat, "main", "orders", USER))
    assert "Read 100 rows with a SELECT query." in out["notes"]
    assert "Table main.orders" in model.sent[0] and "over the first 100 rows" in model.sent[0]
    assert {c.name for c in model.saved[0].columns} == {c["name"] for c in cat["main"]["orders"]}


class Source:
    """A warehouse that records the query it was given."""
    def __init__(self, result=None, allowed=None):
        self.result, self.allowed, self.asked = result or {"columns": ["status"], "rows": [["paid"]]}, allowed, []

    def readable_columns(self, role, schema, table):
        return self.allowed

    def sample(self, schema, table, columns, limit, timeout_s, db_role):
        self.asked.append((table, columns, limit, db_role))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def sample_from(monkeypatch, source, rec, user):
    monkeypatch.setattr(drafting.connectors, "instance", lambda _rec: source)
    return asyncio.run(drafting.draft_from_sample(rec, CAT, "main", "orders", user))


def test_the_sample_runs_as_the_users_database_role_and_reads_only_what_it_may(model, monkeypatch):
    source = Source(allowed={"status", "total"})
    user = {**USER, "identities_json": json.dumps({"c": {"db_role": "analyst"}})}
    out = sample_from(monkeypatch, source, {"id": "c", "access_mode": "impersonate"}, user)
    assert source.asked == [("orders", ["status", "total"], 100, "analyst")]
    assert any("cannot read 3 columns" in n for n in out["notes"])
    with pytest.raises(drafting.DraftError, match="not mapped to a database role"):
        sample_from(monkeypatch, Source(), {"id": "c", "access_mode": "mirror"}, USER)


@pytest.mark.parametrize("result,why", [
    ({"columns": ["status"], "rows": []}, "no rows to sample"),
    (RuntimeError("permission denied for table orders\nDETAIL: more"), "permission denied for table orders"),
])
def test_a_sample_that_cannot_be_read_is_explained(model, monkeypatch, result, why):
    with pytest.raises(drafting.DraftError, match=why):
        sample_from(monkeypatch, Source(result), REC, USER)
    assert not model.sent


def test_names_are_quoted_in_the_sample_query():
    class Probe(Connector):
        def test(self):
            return {}

        def query(self, sql, max_rows, timeout_s, db_role=None):
            self.sql = sql
            return {}

    probe = Probe.__new__(Probe)
    probe.sample("main", 'odd"table', ["a:b", "select"], 100, 5)
    assert probe.sql == 'SELECT "a\\:b", "select" FROM "main"."odd""table" LIMIT 100'


def test_wide_exports_keep_every_column_in_the_sampled_rows():
    header = [f"c{i}" for i in range(90)]
    d = csv_doc(header, [["v"] * 90 for _ in range(200)], "wide.csv")
    assert len(d.sheets[0][1][0]) == 90 and len(d.sheets[0][1][-1]) == documents.MAX_COLS
