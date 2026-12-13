"""The inferred data model: keys and joins, events explained from code, metrics, review and access."""
from __future__ import annotations

import asyncio
import io
import tarfile
import tempfile
import time
from types import SimpleNamespace
from urllib.parse import urlparse

import httpx
import pytest
from sqlalchemy import create_engine, text

from app import codescan, connectors, knowledge, ontology
from app.connectors.github import GitHubRepo

ADMIN_USER = {"email": "alex@demo.neocortex", "id": "u-test"}


def tarball(files: dict[str, str], links: dict[str, str] | None = None) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(f"acme-app-abc123/{name}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        for name, target in (links or {}).items():
            info = tarfile.TarInfo(f"acme-app-abc123/{name}")
            info.type, info.linkname = tarfile.SYMTYPE, target
            tar.addfile(info)
    return buf.getvalue()


def github(files: dict[str, str], *, scopes: str = "", seen: list | None = None) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        if request.url.path == "/repos/acme/web":
            return httpx.Response(200, json={"full_name": "acme/web", "private": True, "default_branch": "main"},
                                  headers={"x-oauth-scopes": scopes})
        if request.url.path == "/repos/acme/web/tarball/main":
            return httpx.Response(200, content=tarball(files))
        return httpx.Response(404)
    return httpx.MockTransport(handle)


# ------------------------------------------------------------------ reading code
def test_scan_finds_calls_constants_and_wrappers():
    files = {
        "src/names.ts": "export const EVENTS = { PLAN_PICKED: 'plan_picked' };",
        "src/Plans.tsx": "function Plans() {\n  return <button onClick={() => analytics.track(EVENTS.PLAN_PICKED, { plan, price: cost(plan) })}>Go</button>;\n}",
        "src/seen.js": "useEffect(() => {\n  gtag('event', 'pricing_viewed');\n}, []);",
        "src/own.js": "function Exit() {\n  sendToWarehouse('left_checkout');\n}",
    }
    found = codescan.find_events(files, known={"left_checkout"})
    plan = found["plan_picked"][0]
    assert (plan.file, plan.line, plan.trigger, plan.component) == ("src/Plans.tsx", 2, "click", "Plans")
    assert plan.properties == ["plan", "price"]
    assert found["pricing_viewed"][0].trigger == "page or screen view"
    assert found["left_checkout"][0].component == "Exit"          # a team's own wrapper, found by the known name
    assert "left_checkout" not in codescan.find_events(files)      # and only by it


def test_snippets_lose_secrets_and_personal_data():
    code = ("const apiKey = 'abcd1234efgh5678';\nconst owner = 'jane.doe@example.com';\n"
            "const t = 'ghp_abcdefghijklmnop1234';\nfunction A() { track('a_happened'); }")
    snippet = codescan.find_events({"a.js": code})["a_happened"][0].snippet
    for secret in ("abcd1234efgh5678", "jane.doe@example.com", "ghp_abcdefghijklmnop1234"):
        assert secret not in snippet
    assert "a_happened" in snippet


def test_archive_reads_only_source_files():
    data = tarball({"src/a.js": "track('x')", "node_modules/b.js": "track('y')", "dist/c.js": "track('z')",
                    "src/a.test.js": "track('t')", "notes.pdf": "x"}, links={"src/link.js": "/etc/passwd"})
    assert list(codescan.files_from_archive(data)) == ["src/a.js"]
    with pytest.raises(ValueError):
        codescan.files_from_archive(b"not an archive")


def test_github_is_read_only(monkeypatch):
    seen: list = []
    monkeypatch.setattr(GitHubRepo, "transport", github({"a.js": "track('x')"}, seen=seen))
    repo = GitHubRepo({"id": "r"}, {"repo": "acme/web"}, {"token": "github_pat_example"})
    assert repo.test()["ok"]
    assert list(codescan.files_from_archive(repo.archive())) == ["a.js"]
    assert {r.method for r in seen} == {"GET"}
    assert {r.url.host for r in seen} == {"api.github.com"}


def test_github_refuses_a_token_that_can_write(monkeypatch):
    monkeypatch.setattr(GitHubRepo, "transport", github({}, scopes="repo, read:org"))
    res = GitHubRepo({"id": "r"}, {"repo": "acme/web"}, {"token": "ghp_classic"}).test()
    assert not res["ok"] and "can write" in res["detail"]


@pytest.mark.parametrize("values", [{"repo": "not a repo"}, {"repo": "acme/.."}, {"repo": "acme/web", "branch": "../x"}])
def test_github_rejects_odd_names(values):
    with pytest.raises(connectors.ConnectorError):
        GitHubRepo.clean(values)


# ------------------------------------------------------------------ the whole inference, through the API
def wait(client, cid: str) -> dict:
    end = time.time() + 120
    while time.time() < end:
        view = client.get(f"/api/admin/model/{cid}").json()
        if view["run"] and view["run"]["status"] != "running":
            return view
        time.sleep(0.3)
    raise AssertionError("inference did not finish")


@pytest.fixture(scope="module")
def acme(admin):
    r = admin.post("/api/admin/connectors", json={"kind": "acme_demo", "name": "ACME test", "values": {}, "access_mode": "manual"})
    assert r.status_code == 200, r.text
    cid = r.json()["id"]
    assert r.json()["exposed_tables"] == 30          # synthetic demo data is shared at once
    assert admin.post(f"/api/admin/model/{cid}/infer").status_code == 200
    view = wait(admin, cid)
    assert view["run"]["status"] == "done", view["run"]
    yield cid, view
    admin.delete(f"/api/admin/connectors/{cid}")


def test_keys_joins_and_events(acme):
    _, view = acme
    tables = {t["table"]: t for t in view["tables"]}
    assert tables["claim"]["primary_key"] == ["claim_identifier"]
    assert tables["app_events"]["kind"] == "events" and tables["loss_payment"]["kind"] == "subtype"
    joins = {(j["from_table"], j["from_column"], j["to_table"]) for j in view["relationships"]}
    assert ("claim_amount", "claim_identifier", "claim") in joins
    assert ("loss_payment", "claim_amount_identifier", "claim_amount") in joins
    assert {j["status"] for j in view["relationships"]} == {"Draft"}
    events = {e["name"]: e for e in view["events"]}
    assert events["policy_purchased"]["state"] == "both" and events["policy_purchased"]["fired_on"] == "click"
    assert events["policy_purchased"]["refs"][0]["file"] == "src/quote/Checkout.jsx"
    assert events["legacy_sync_completed"]["state"] == "data_only"
    assert events["chat_opened"]["state"] == "code_only"
    assert any(q["about"] == "legacy_sync_completed" for q in view["questions"])


def test_personal_columns_are_marked_and_their_values_kept_out(acme):
    _, view = acme
    person = next(t for t in view["tables"] if t["table"] == "person")
    first = next(c for c in person["columns"] if c["name"] == "first_name")
    assert first["pii"] and first["codes"] == []


def test_metrics_run_live_and_drafts_are_hidden_from_agents(acme, admin):
    cid, view = acme
    metrics = {m["name"]: m for m in view["metrics"]}
    assert metrics["Total loss payment amount"]["status"] == "Draft"
    r = admin.post(f"/api/admin/model/{cid}/metrics/{metrics['Number of claims']['id']}/value")
    assert r.json() == {"value": 2}
    assert not any(m["name"] in metrics for m in knowledge.approved_metrics())


def test_dictionary_gets_drafts(acme, admin):
    cid, _ = acme
    claim = next(t for t in admin.get(f"/api/admin/dictionary/{cid}").json()["tables"] if t["name"] == "claim")
    assert claim["status"] == "Draft" and claim["description"] and claim["updated_by"] == "NeoCortex"
    assert claim["columns"][0]["business_name"] == "Claim ID"


def test_a_second_run_keeps_what_people_decided(acme, admin):
    cid, view = acme
    join = view["relationships"][0]
    assert admin.put(f"/api/admin/model/{cid}/relationships/{join['id']}", json={"status": "Rejected"}).status_code == 200
    body = {"name": "quote_started", "meaning": "A visitor asked for a price.", "status": "Approved"}
    assert admin.put(f"/api/admin/model/{cid}/events", json=body).status_code == 200
    put = {"description": "Claims, as the claims team sees them.", "status": "Approved", "columns": {}}
    assert admin.put(f"/api/admin/dictionary/{cid}/tables/main/claim", json=put).status_code == 200

    assert admin.post(f"/api/admin/model/{cid}/infer").status_code == 200
    again = wait(admin, cid)
    assert again["run"]["status"] == "done"
    assert next(j for j in again["relationships"] if j["id"] == join["id"])["status"] == "Rejected"
    quote = next(e for e in again["events"] if e["name"] == "quote_started")
    assert (quote["meaning"], quote["status"]) == ("A visitor asked for a price.", "Approved")
    claim = next(t for t in again["tables"] if t["table"] == "claim")
    assert (claim["description"], claim["status"]) == ("Claims, as the claims team sees them.", "Approved")
    assert len(again["metrics"]) == len(view["metrics"])          # drafts are replaced, not piled up


def test_only_stewards_and_admins(acme, pm):
    cid, _ = acme
    assert pm.get("/api/admin/model").status_code == 403
    assert pm.get(f"/api/admin/model/{cid}").status_code == 403
    assert pm.post(f"/api/admin/model/{cid}/infer").status_code == 403


def test_another_organization_sees_nothing(acme, staff):
    cid, _ = acme
    assert staff.get(f"/api/admin/model/{cid}").status_code in (403, 404)


def test_declared_keys_are_used(admin):
    warehouses = admin.get("/api/admin/model").json()["warehouses"]
    nova = next(w for w in warehouses if w["kind"] == "demo_warehouse")
    from app.db import reflect_schema
    rec = connectors.get(nova["id"])
    keys = connectors.instance(rec).constraints()["primary_keys"]
    assert keys and {t for _, t in keys} <= set(reflect_schema())


# ------------------------------------------------------------------ in process: a connected repository and a model
def run_in_process(monkeypatch, name: str, **patches):
    for key, value in patches.items():
        monkeypatch.setattr(ontology, key, value)
    rec = connectors.create("acme_demo", name, {}, "manual", ADMIN_USER)
    summary = asyncio.run(ontology.infer(rec, ADMIN_USER["id"], lambda _: None))
    return rec, summary, ontology.view(rec)


def forget(*recs):
    for rec in recs:
        connectors.delete(rec["id"])
        knowledge.delete_connector_entries(rec["id"])
        ontology.delete_connector(rec["id"])


def test_events_are_explained_from_the_connected_repository(monkeypatch):
    code = "export function Hero() {\n  return <button onClick={() => track('quote_started')}>Price</button>;\n}"
    monkeypatch.setattr(GitHubRepo, "transport", github({"web/Hero.jsx": code}))
    repo = connectors.create("github", "acme/web", {"repo": "acme/web"}, "manual", ADMIN_USER)
    rec, _, view = run_in_process(monkeypatch, "ACME with repo")
    try:
        event = next(e for e in view["events"] if e["name"] == "quote_started")
        assert event["refs"][0]["repo"] == "acme/web" and event["refs"][0]["file"] == "web/Hero.jsx"
        assert next(e for e in view["events"] if e["name"] == "claim_submitted")["state"] == "data_only"
        forget(repo)                  # revoking the repository removes its code from what was stored
        assert next(e for e in ontology.view(rec)["events"] if e["name"] == "quote_started")["refs"] == []
    finally:
        forget(rec, repo)


def test_model_output_is_checked_before_it_is_used(monkeypatch):
    asked: list[str] = []

    async def ask(key, text, output_type, user_id):
        asked.append(key)
        if output_type is ontology.TableMeanings:
            return ontology.TableMeanings(tables=[
                ontology.TableMeaning(table="claim", entity="Insurance claim", columns=[
                    ontology.ColumnMeaning(name="claim_identifier", business_name="Claim number"),
                    ontology.ColumnMeaning(name="made_up_column", business_name="Nothing")]),
                ontology.TableMeaning(table="made_up_table", entity="Ghost")])
        if output_type is ontology.EventMeanings:
            return ontology.EventMeanings(events=[ontology.EventMeaning(name="quote_started", meaning="Asked for a price."),
                                                  ontology.EventMeaning(name="made_up_event", meaning="x")])
        return ontology.MetricIdeas(metrics=[
            ontology.MetricIdea(name="Claims paid in full", definition="Counted from the claims table.", sql="SELECT COUNT(*) FROM claim"),
            ontology.MetricIdea(name="Destroy", definition="Counted from the claims table.", sql="DELETE FROM claim"),
            ontology.MetricIdea(name="Ghost", definition="Counted from the claims table.", sql="SELECT COUNT(*) FROM made_up_table"),
            ontology.MetricIdea(name="Names", definition="Counted from the claims table.", sql="SELECT COUNT(first_name) FROM person")])

    live = SimpleNamespace(llm_mode="live", sql_timeout_s=10)
    rec, summary, view = run_in_process(monkeypatch, "ACME with model", _ask=ask, settings=live)
    try:
        assert summary["used_model"] and {"infer_table", "infer_event", "infer_metrics"} <= set(asked)
        claim = next(t for t in view["tables"] if t["table"] == "claim")
        assert claim["entity"] == "Insurance claim"
        assert "made_up_column" not in {c["name"] for c in claim["columns"]}
        assert "made_up_table" not in {t["table"] for t in view["tables"]}
        assert next(e for e in view["events"] if e["name"] == "quote_started")["meaning"] == "Asked for a price."
        assert "made_up_event" not in {e["name"] for e in view["events"]}
        names = {m["name"] for m in view["metrics"]}
        assert "Claims paid in full" in names and not names & {"Destroy", "Ghost", "Names"}
        assert summary["metrics_rejected"] == 3
        # another warehouse of the same shape already has these names, so this one's are told apart
        assert "Total claim amount (ACME with model)" in names
    finally:
        forget(rec)


# ------------------------------------------------------------------ a real PostgreSQL, read by a role with SELECT only
@pytest.fixture(scope="module")
def postgres():
    pgserver = pytest.importorskip("pgserver")
    srv = pgserver.get_server(tempfile.mkdtemp(prefix="nc_onto_pg_"), cleanup_mode="stop")
    u = urlparse(srv.get_uri())
    eng = create_engine(f"postgresql+psycopg://postgres@{u.hostname}:{u.port}/postgres", isolation_level="AUTOCOMMIT")
    with eng.connect() as c:
        for stmt in [
            "CREATE ROLE onto_reader LOGIN PASSWORD 'pw-onto-reader-1'",
            "CREATE TABLE accounts (id int PRIMARY KEY, plan_type text, signed_up timestamptz, prefs json)",
            "CREATE TABLE tickets (id int PRIMARY KEY, account_id int REFERENCES accounts, open_date date, "
            "close_date date, refund_amount numeric)",
            "CREATE TABLE usage_events (event_id int, event_name text, occurred_at timestamptz, user_id text, account_id int)",
            "INSERT INTO accounts VALUES (1,'free','2026-01-01','[1]'),(2,'paid','2026-02-01',NULL),(3,'paid','2026-03-01',NULL)",
            "INSERT INTO tickets VALUES (1,1,'2026-01-02','2026-01-04',10.5),(2,2,'2026-02-02','2026-02-06',4.5)",
            "INSERT INTO usage_events VALUES (1,'plan_opened','2026-01-01','u1',1),(2,'plan_opened','2026-01-02','u2',2),"
            "(3,'plan_upgraded','2026-01-03','u2',2)",
            "GRANT SELECT ON accounts, tickets, usage_events TO onto_reader",
        ]:
            c.execute(text(stmt))
    yield {"host": u.hostname, "port": u.port}
    srv.cleanup()


def test_inference_on_postgres(postgres):
    rec = connectors.create("postgres", "Inference Postgres", {
        "host": postgres["host"], "port": postgres["port"], "database": "postgres", "user": "onto_reader",
        "password": "pw-onto-reader-1", "sslmode": "disable", "schema": "public"}, "manual", ADMIN_USER)
    try:
        cat = connectors.catalog_of(rec, refresh=True)["public"]
        connectors.set_scope(rec["id"], [{"schema": "public", "table": t} for t in cat])
        rec = connectors.get(rec["id"])
        asyncio.run(ontology.infer(rec, ADMIN_USER["id"], lambda _: None))
        view = ontology.view(rec)
        tables = {t["table"]: t for t in view["tables"]}
        assert tables["accounts"]["primary_key"] == ["id"] and tables["accounts"]["key_source"] == "declared"
        cols = {c["name"]: c for c in tables["accounts"]["columns"]}
        assert cols["plan_type"]["codes"] == ["free", "paid"] and cols["plan_type"]["distinct"] == 2
        assert cols["prefs"]["null_pct"] == 67          # counted, though PostgreSQL cannot compare json values
        joins = {(j["from_table"], j["from_column"], j["to_table"]): j for j in view["relationships"]}
        assert joins["tickets", "account_id", "accounts"]["evidence"] == "Declared foreign key in the database."
        assert joins["usage_events", "account_id", "accounts"]["match_pct"] == 100
        events = {e["name"]: e["count"] for e in view["events"]}
        assert events == {"plan_opened": 2, "plan_upgraded": 1}
        values = {m["name"]: ontology.metric_value(rec, m["id"])[1] for m in view["metrics"]}
        assert values["Total refund amount"] == 15 and values["Average days to close a ticket"] == 3
        # the ACME warehouse may already hold the plain name, so match on the start
        assert next(v for n, v in values.items() if n.startswith("Active users")) == 2
    finally:
        forget(rec)
