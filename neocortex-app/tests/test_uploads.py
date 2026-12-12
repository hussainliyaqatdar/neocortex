"""Uploading dictionaries and metric documents: file reading, drafting, approval, and the guard rails."""
import asyncio
import dataclasses
import io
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


def test_a_file_that_unzips_too_large_is_refused():
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("big.xml", b"0" * (documents.MAX_UNZIPPED + 1))
    with pytest.raises(documents.DocumentError, match="100 MB"):
        documents.read("a.xlsx", buf.getvalue())


# ------------------------------------------------------------------ permissions
def test_pm_cannot_upload_or_review(pm, demo_id):
    for r in (upload(pm, f"/api/admin/dictionary/{demo_id}/documents", "a.csv", b"column,description\nid,x\n"),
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
    r = upload(admin, f"/api/admin/dictionary/{demo_id}/documents", "dictionary.csv", CSV)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["drafted"] == 2
    assert "invoices" in out["document"]["note"] and "1 unknown column" in out["document"]["note"]
    assert _schema_text(PM) == before                                # agents do not see drafts

    view = admin.get(f"/api/admin/dictionary/{demo_id}").json()
    orders = next(t for t in view["tables"] if t["name"] == "orders")
    s = orders["suggestion"]
    assert s["description"] == "One row per order placed" and s["filename"] == "dictionary.csv"
    assert list(s["columns"]) == ["total"] and view["documents"][0]["filename"] == "dictionary.csv"

    cols = {c["name"]: {"description": c["description"], "pii": c["pii"]} for c in orders["columns"]}
    cols["total"]["description"] = "Order value including shipping, edited by the steward"
    a = admin.post(f"/api/admin/suggestions/{s['id']}/accept-table",
                   json={"description": s["description"], "status": "Draft", "columns": cols})
    assert a.status_code == 200 and a.json()["status"] == "Approved"
    assert "edited by the steward" in _schema_text(PM)
    again = admin.post(f"/api/admin/suggestions/{s['id']}/accept-table", json={})
    assert again.status_code == 404                                  # a draft is decided once


def test_rejected_and_replaced_dictionary_drafts(admin, demo_id, clean):
    url = f"/api/admin/dictionary/{demo_id}/documents"
    assert upload(admin, url, "a.csv", b"table,column,description\norders,total,First wording\n").json()["drafted"] == 1
    assert upload(admin, url, "b.csv", b"table,column,description\norders,total,Second wording\n").json()["drafted"] == 1
    [s] = drafting.pending("table", demo_id)                         # the newer upload replaced the older draft
    assert s["columns"]["total"]["description"] == "Second wording"
    assert admin.delete(f"/api/admin/suggestions/{s['id']}").status_code == 200
    assert drafting.pending("table", demo_id) == []
    assert "Second wording" not in _schema_text(PM)


def test_yaml_dictionary_and_removing_an_upload(admin, demo_id, clean):
    yml = b"tables:\n  sessions:\n    description: One visit to the shop\n    columns:\n      id: {description: Visit id}\n"
    r = upload(admin, f"/api/admin/dictionary/{demo_id}/documents", "d.yaml", yml).json()
    assert r["drafted"] == 1
    assert admin.delete(f"/api/admin/documents/{r['document']['id']}").status_code == 200
    assert drafting.pending("table", demo_id) == []


def test_free_text_needs_a_model_in_demo_mode(admin, demo_id):
    r = upload(admin, f"/api/admin/dictionary/{demo_id}/documents", "notes.txt", b"Orders hold purchases.")
    assert r.status_code == 400 and "model key" in r.json()["detail"]


def test_unapproved_warehouse_schema_is_not_sent_to_the_model(admin, monkeypatch):
    monkeypatch.setattr(drafting, "settings", dataclasses.replace(drafting.settings, llm_mode_setting="live"))
    monkeypatch.setattr(connectors, "cloud_ok", lambda rec: False)
    monkeypatch.setattr(connectors, "catalog_of", lambda rec, refresh=False: {"main": {"orders": []}})
    rec = next(r for r in connectors.list_all() if r["kind"] == "demo_warehouse")
    doc = documents.read("n.txt", b"Orders hold purchases.")
    with pytest.raises(drafting.DraftError, match="not approved for the cloud"):
        asyncio.run(drafting.draft_dictionary(rec, doc, 1, {"id": "u", "email": "a@b.c"}))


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
