"""Uploading dictionaries and metric documents: file reading, drafting, approval, and the guard rails."""
import asyncio
import dataclasses
import io
import json
import struct

import pytest

from app import connectors, documents, drafting, knowledge, policy
from app.context import schema_for_role

from .conftest import PM

CSRF_ONLY = {"x-nc-csrf": "1"}


def upload(client, path, name, data):
    return client.post(path, files={"file": (name, data, "application/octet-stream")})


@pytest.fixture(scope="module")
def demo_id(admin):
    return next(c["id"] for c in admin.get("/api/admin/connectors").json()["connectors"] if c["kind"] == "demo_warehouse")


@pytest.fixture()
def clean(admin, demo_id):
    """Put the context layer back as it was, and drop every upload made by the test."""
    before = knowledge.table_entries(demo_id)
    areas = {a["id"] for a in knowledge.list_areas()}
    metrics = {m["id"]: m for a in knowledge.list_areas() for m in a["metrics"]}
    yield
    for kind, cid in (("dictionary", demo_id), ("metrics", None)):
        for d in drafting.documents(kind, cid):
            drafting.delete_document(d["id"])
    for (schema, table), e in before.items():
        knowledge.save_table(demo_id, schema, table, description=e["description"], status=e["status"], columns=e["columns"],
                             user_email="system")
    for a in knowledge.list_areas():
        for m in a["metrics"]:
            if m["id"] not in metrics:
                knowledge.delete_metric(m["id"])
            elif m != metrics[m["id"]]:
                knowledge.update_metric(m["id"], {k: metrics[m["id"]][k] for k in
                                                  ("name", "definition", "status", "owner", "grain", "caveat", "area_id")},
                                        user_email="system", can_approve=True)
        if a["id"] not in areas:
            knowledge.delete_area(a["id"])


def table_url(cid, table, what="documents", schema="main"):
    return f"/api/admin/dictionary/{cid}/tables/{schema}/{table}/{what}"


def _schema_text(email):
    from app import appdb
    ep = policy.effective(appdb.get_one(appdb.users, email=email))
    rec = connectors.get(ep.sql_connector_id)
    return schema_for_role(ep, connectors.schema_of(rec))


# ------------------------------------------------------------------ reading files
def test_reads_office_files_and_pdf():
    from docx import Document as Docx
    from openpyxl import Workbook
    from pptx import Presentation
    import xlwt

    wb = Workbook()
    wb.active.title = "orders"
    wb.active.append(["column", "description"])
    wb.active.append(["total", "Order total"])
    buf = io.BytesIO()
    wb.save(buf)
    d = documents.read("a.xlsx", buf.getvalue())
    assert d.sheets[0][0] == "orders" and "Order total" in d.text

    old = xlwt.Workbook()
    sheet = old.add_sheet("kpis")
    for i, row in enumerate([["metric", "definition"], ["CSAT", "Average rating"]]):
        for j, v in enumerate(row):
            sheet.write(i, j, v)
    buf = io.BytesIO()
    old.save(buf)
    assert [m.name for m in drafting.parse_metrics(documents.read("a.xls", buf.getvalue()))] == ["CSAT"]

    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = "Activation rate"
    slide.placeholders[1].text = "Activated accounts divided by new accounts"
    buf = io.BytesIO()
    prs.save(buf)
    assert "Activated accounts divided" in documents.read("a.pptx", buf.getvalue()).text

    doc = Docx()
    doc.add_paragraph("Churn is the share of accounts lost in a month.")
    buf = io.BytesIO()
    doc.save(buf)
    assert "Churn is the share" in documents.read("a.docx", buf.getvalue()).text

    assert "Checkout conversion" in documents.read("a.pdf", _pdf("Checkout conversion is orders over checkouts")).text


def test_reads_the_text_records_of_a_legacy_ppt_stream():
    def rec(ver, rtype, body):
        return struct.pack("<HHI", ver, rtype, len(body)) + body

    atoms = rec(0, 0x0FA0, "Net revenue".encode("utf-16-le")) + rec(0, 0x0FA8, b"Revenue minus refunds")
    stream = rec(0x000F, 0x03E8, atoms) + rec(0, 0x1234, b"ignored")
    assert documents.ppt_records_text(stream) == ["Net revenue", "Revenue minus refunds"]


def _pdf(text):
    """A one-page PDF with a line of text, written by hand so the tests need no PDF writer."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = b"%PDF-1.4\n", []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (i, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1) + b"".join(b"%010d 00000 n \n" % o for o in offsets)
    return out + b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF" % (len(objs) + 1, xref)


@pytest.mark.parametrize("name,data,why", [
    ("a.exe", b"MZ", "Unsupported"), ("a.csv", b"", "empty"), ("a.pdf", b"not a pdf", "Could not read"),
    ("a.xlsx", b"not a zip", "valid Office file"), ("a.txt", b"x" * (documents.MAX_BYTES + 1), "too large"),
])
def test_bad_files_are_refused_with_a_plain_message(name, data, why):
    with pytest.raises(documents.DocumentError, match=why):
        documents.read(name, data)


def test_a_file_that_unzips_too_large_is_refused(monkeypatch):
    import zipfile
    monkeypatch.setattr(documents, "MAX_UNZIPPED", 1024 * 1024)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("big.xml", b"0" * (documents.MAX_UNZIPPED + 1))
    with pytest.raises(documents.DocumentError, match="expands to more than 1 MB"):
        documents.read("a.xlsx", buf.getvalue())


# ------------------------------------------------------------------ permissions
def test_pm_cannot_upload_or_review(pm, demo_id):
    for r in (upload(pm, table_url(demo_id, "orders"), "a.csv", b"column,description\nid,x\n"),
              pm.post(table_url(demo_id, "orders", "sample-draft")),
              upload(pm, "/api/admin/metrics/documents", "a.csv", b"metric,definition\nA,Counts things\n"),
              pm.delete("/api/admin/documents/x"), pm.delete("/api/admin/suggestions/x"),
              pm.post("/api/admin/suggestions/x/accept-table", json={}),
              pm.post("/api/admin/suggestions/x/accept-metric", json={})):
        assert r.status_code == 403


def test_upload_needs_the_csrf_header(admin, demo_id):
    r = admin.post("/api/admin/metrics/documents", files={"file": ("a.csv", b"metric,definition\nA,Counts\n")},
                   headers={"x-nc-csrf": "0"})
    assert r.status_code == 403


# ------------------------------------------------------------------ dictionary drafts
CSV = (b"table,column,description,pii\n"
       b"orders,,One row per order placed,\n"
       b"orders,total,Order value including shipping,\n"
       b"orders,not_a_column,Nothing,\n"
       b"customers,country,Where the customer is billed,yes\n"
       b"invoices,id,A table this warehouse does not have,\n")


def test_uploaded_dictionary_waits_for_approval(admin, demo_id, clean):
    before = _schema_text(PM)
    r = upload(admin, table_url(demo_id, "orders"), "dictionary.csv", CSV)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["drafted"] == 1                                       # only the table it was uploaded for
    assert "Ignored 2 other tables" in out["document"]["note"] and "1 unknown column" in out["document"]["note"]
    assert _schema_text(PM) == before                                # agents do not see drafts

    view = admin.get(f"/api/admin/dictionary/{demo_id}").json()
    tables = {t["name"]: t for t in view["tables"]}
    orders = tables["orders"]
    s = orders["suggestion"]
    assert s["description"] == "One row per order placed" and s["filename"] == "dictionary.csv"
    assert list(s["columns"]) == ["total"] and orders["documents"][0]["filename"] == "dictionary.csv"
    assert tables["customers"]["suggestion"] is None and tables["customers"]["documents"] == []

    cols = {c["name"]: {"description": c["description"], "pii": c["pii"]} for c in orders["columns"]}
    cols["total"]["description"] = "Order value including shipping, edited by the steward"
    a = admin.post(f"/api/admin/suggestions/{s['id']}/accept-table",
                   json={"description": s["description"], "status": "Draft", "columns": cols})
    assert a.status_code == 200 and a.json()["status"] == "Approved"
    assert "edited by the steward" in _schema_text(PM)
    again = admin.post(f"/api/admin/suggestions/{s['id']}/accept-table", json={})
    assert again.status_code == 404                                  # a draft is decided once


def test_rejected_and_replaced_dictionary_drafts(admin, demo_id, clean):
    url = table_url(demo_id, "orders")
    assert upload(admin, url, "a.csv", b"column,description\ntotal,First wording\n").json()["drafted"] == 1
    assert upload(admin, url, "b.csv", b"column,description\ntotal,Second wording\n").json()["drafted"] == 1
    [s] = drafting.pending("table", demo_id)                         # the newer upload replaced the older draft
    assert s["columns"]["total"]["description"] == "Second wording"
    assert admin.delete(f"/api/admin/suggestions/{s['id']}").status_code == 200
    assert drafting.pending("table", demo_id) == []
    assert "Second wording" not in _schema_text(PM)


def test_yaml_dictionary_and_removing_an_upload(admin, demo_id, clean):
    yml = b"tables:\n  sessions:\n    description: One visit to the shop\n    columns:\n      id: {description: Visit id}\n"
    r = upload(admin, table_url(demo_id, "sessions"), "d.yaml", yml).json()
    assert r["drafted"] == 1
    assert admin.delete(f"/api/admin/documents/{r['document']['id']}").status_code == 200
    assert drafting.pending("table", demo_id) == []


@pytest.mark.parametrize("body,why", [
    (b"table,column,description\ninvoices,id,Invoice number\n", "Not in this warehouse: invoices"),
    (b"table,column,description\ncustomers,country,Billing country\n", "describes customers, not orders"),
    (b"column,description\nsku,Stock code\nbin,Shelf\nqty,Count\n", "Most of the columns"),
])
def test_a_dictionary_about_something_else_is_refused(admin, demo_id, clean, body, why):
    r = upload(admin, table_url(demo_id, "orders"), "d.csv", body)
    assert r.status_code == 400 and why in r.json()["detail"], r.text
    assert drafting.pending("table", demo_id) == [] and drafting.documents("dictionary", demo_id) == []


def test_only_tables_of_a_connected_warehouse_can_have_a_dictionary(admin, demo_id):
    body = b"column,description\nid,x\n"
    for url in (table_url(demo_id, "invoices"), table_url(demo_id, "orders", schema="other")):
        r = upload(admin, url, "d.csv", body)
        assert r.status_code == 404 and "not found in this warehouse" in r.json()["detail"]
    assert admin.post(table_url(demo_id, "invoices", "sample-draft")).status_code == 404
    assert upload(admin, table_url("nope", "orders"), "d.csv", body).status_code == 404
    assert upload(admin, f"/api/admin/dictionary/{demo_id}/documents", "d.csv", body).status_code in (404, 405)


def test_a_disabled_warehouse_takes_no_dictionary(admin, demo_id):
    admin.patch(f"/api/admin/connectors/{demo_id}", json={"enabled": False})
    try:
        r = upload(admin, table_url(demo_id, "orders"), "d.csv", b"column,description\nid,x\n")
        assert r.status_code == 400 and "disabled" in r.json()["detail"]
    finally:
        admin.patch(f"/api/admin/connectors/{demo_id}", json={"enabled": True})


def test_free_text_needs_a_model_in_demo_mode(admin, demo_id):
    r = upload(admin, table_url(demo_id, "orders"), "notes.txt", b"Orders hold purchases.")
    assert r.status_code == 400 and "model key" in r.json()["detail"]
    r = admin.post(table_url(demo_id, "orders", "sample-draft"))
    assert r.status_code == 400 and "model key" in r.json()["detail"]


def test_unapproved_warehouse_schema_is_not_sent_to_the_model(admin, monkeypatch):
    monkeypatch.setattr(drafting, "settings", dataclasses.replace(drafting.settings, llm_mode_setting="live"))
    monkeypatch.setattr(connectors, "cloud_ok", lambda rec: False)
    rec = next(r for r in connectors.list_all() if r["kind"] == "demo_warehouse")
    doc = documents.read("n.txt", b"Orders hold purchases.")
    with pytest.raises(drafting.DraftError, match="not approved for the cloud"):
        asyncio.run(drafting.draft_table(rec, {"main": {"orders": []}}, "main", "orders", doc, 1,
                                         {"id": "u", "email": "a@b.c"}))


# ------------------------------------------------------------------ metric drafts
METRICS = (b"Business area,Metric,Definition,Formula,Owner\n"
           b"Customer Support,CSAT,Average satisfaction score,avg(csat),Support lead\n"
           b"Product,checkout_conversion,Orders divided by checkout starts in the same week,,\n"
           b"Product,x,short,,\n")


def test_uploaded_metrics_wait_for_approval(admin, clean):
    r = upload(admin, "/api/admin/metrics/documents", "kpis.csv", METRICS)
    assert r.status_code == 200, r.text
    assert r.json()["drafted"] == 2 and "Skipped 1 item" in r.json()["document"]["note"]
    before = _schema_text(PM)
    assert "CSAT" not in before

    d = admin.get("/api/admin/metrics").json()
    drafts = {s["name"]: s for s in d["suggestions"]}
    assert drafts["CSAT"]["area"] == "Customer Support" and "avg(csat)" in drafts["CSAT"]["definition"]
    assert drafts["CSAT"]["target_id"] is None and drafts["checkout_conversion"]["target_id"]
    assert "same week" not in before                                 # the approved wording is still in use

    for s in drafts.values():
        a = admin.post(f"/api/admin/suggestions/{s['id']}/accept-metric",
                       json={k: s[k] for k in ("area", "name", "definition", "owner", "grain", "caveat")})
        assert a.status_code == 200, a.text
        assert a.json()["status"] == "Approved"
    text = _schema_text(PM)
    assert "CSAT (Customer Support)" in text and "same week" in text
    assert admin.get("/api/admin/metrics").json()["suggestions"] == []


def test_approving_an_unchanged_upload_drafts_nothing(admin, clean):
    m = next(x for a in knowledge.list_areas() for x in a["metrics"])
    body = f'metric,definition\n{m["name"]},"{m["definition"]}"\n'.encode()
    r = upload(admin, "/api/admin/metrics/documents", "same.csv", body)
    assert r.status_code == 200 and r.json()["drafted"] == 0, r.text


def test_a_failed_approval_leaves_no_empty_area(admin, clean):
    upload(admin, "/api/admin/metrics/documents", "n.csv", b"area,metric,definition\nBrand New,Fresh metric,Counts fresh things\n")
    [s] = drafting.pending("metric")
    r = admin.post(f"/api/admin/suggestions/{s['id']}/accept-metric", json={"name": "checkout_conversion"})
    assert r.status_code == 400 and "already exists" in r.json()["detail"]
    assert "Brand New" not in [a["name"] for a in knowledge.list_areas()]
    assert drafting.pending("metric")                                # still waiting for a decision


def test_a_long_csv_is_read_past_the_old_row_limit_and_says_when_it_is_cut(monkeypatch):
    body = ("table,column,description\n" + "".join(f"orders,c{i},What column {i} holds\n" for i in range(8000))).encode()
    d = documents.read("big.csv", body)
    assert len(d.sheets[0][1]) == 8001 and not d.rows_cut and d.truncated        # all rows kept, text shortened
    assert len(drafting.parse_dictionary(d)[0].columns) == 8000
    monkeypatch.setattr(documents, "MAX_ROWS", 100)
    cut = documents.read("big.csv", body)
    assert len(cut.sheets[0][1]) == 100 and cut.rows_cut


def test_row_limit_covers_the_whole_workbook(monkeypatch):
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    for ws in (wb.active, wb.create_sheet("two")):
        for i in range(6):
            ws.append(["a", i])
    buf = io.BytesIO()
    wb.save(buf)
    monkeypatch.setattr(documents, "MAX_ROWS", 9)
    monkeypatch.setattr(documents, "HEAD_ROWS", 0)
    d = documents.read("a.xlsx", buf.getvalue())
    assert [len(r) for _n, r in d.sheets] == [6, 3] and d.rows_cut


def test_large_json_and_yaml_are_parsed_whole_and_capped():
    tables = {f"t{i}": {"description": "x" * 200} for i in range(1000)}
    for name in ("d.json", "d.yaml"):
        d = documents.read(name, json.dumps({"tables": tables}).encode())
        assert d.truncated and len(drafting.parse_dictionary(d)) == 1000
    with pytest.raises(documents.DocumentError, match="limited to 3 MB"):
        documents.read("d.json", b" " * (documents.MAX_STRUCTURED + 1))


def test_windows_encoded_text_still_reads():
    assert "café" in documents.read("a.txt", "café".encode("cp1252")).text
    assert "café" in documents.read("a.txt", "café".encode("utf-8")).text


@pytest.mark.parametrize("name", ["a.docx", "a.pptx"])
def test_word_and_slide_files_have_a_text_limit_that_pictures_do_not_count_towards(monkeypatch, name):
    import zipfile
    monkeypatch.setattr(documents, "MAX_XML", 1024 * 1024)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", b"x" * (2 * 1024 * 1024))
    with pytest.raises(documents.DocumentError, match="more than 1 MB of text"):
        documents.read(name, buf.getvalue())
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("ppt/media/picture.bin", b"x" * (2 * 1024 * 1024))
    with pytest.raises(documents.DocumentError, match="Could not read"):     # past the size checks, just not a real file
        documents.read(name, buf.getvalue())


def test_the_note_says_when_part_of_a_file_was_not_read():
    cut = documents.Document(name="a.csv", ext=".csv", text="x", truncated=True, rows_cut=True)
    assert drafting._cut_notes(cut, "Read directly from the file.") == ["Only the first 50,000 rows were read."]
    assert "120,000 characters" in drafting._cut_notes(cut, "Read by the model.")[1]
