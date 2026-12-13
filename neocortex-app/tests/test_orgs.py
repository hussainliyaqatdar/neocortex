"""Organizations, invitations and password links, the internal panel, and upgrading an older database."""
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import create_engine, text, update

from app import accounts, appdb, mailer
from app.config import settings

from .conftest import ADMIN, OUTBOX, PM, PW, ROOT, STAFF, Api, emailed_token, join

SHIP = "Checkout drop-off is driven by shipping costs that appear too late in the flow."
NEW_PW = "Another-Passw0rd-9"


def url(server_client) -> str:
    return str(server_client.base_url).rstrip("/")


def login(server: str, email: str, password: str) -> int:
    return Api(server).post("/api/auth/login", json={"email": email, "password": password}).status_code


def mail_count(to: str) -> int:
    return sum(f.read_text(encoding="utf-8").startswith(f"To: {to}\n") for f in OUTBOX.glob("*.eml"))


@pytest.fixture(scope="module")
def acme(server, staff):
    """A second organization with demo data and its own admin, invited by the internal team."""
    r = staff.post("/api/internal/orgs", json={"name": "Acme", "demo_data": True, "admin_name": "Ada",
                                               "admin_email": "ada@acme.test"})
    assert r.status_code == 200, r.text
    web = Api(server)
    token = emailed_token("ada@acme.test")
    assert web.post("/api/auth/set-password", json={"token": token, "password": PW}).status_code == 200
    return {"id": r.json()["id"], "admin": Api(server, "ada@acme.test")}


@pytest.fixture(scope="module")
def nova(admin):
    """Ids that belong to the default organization."""
    cons = admin.get("/api/admin/connectors").json()["connectors"]
    return {"warehouse": next(c["id"] for c in cons if c["kind"] == "demo_warehouse"),
            "users": {u["email"]: u["id"] for u in admin.get("/api/admin/users").json()["users"]}}


# ------------------------------------------------------------------ one organization never sees another

def test_each_organization_has_its_own_people_sources_and_history(server, admin, pm, acme, nova):
    b = acme["admin"]
    mine = b.get("/api/admin/connectors").json()["connectors"]
    assert {c["kind"] for c in mine} == {"demo_warehouse", "granola"}
    assert nova["warehouse"] not in {c["id"] for c in mine}
    assert [u["email"] for u in b.get("/api/admin/users").json()["users"]] == ["ada@acme.test"]
    theirs = pm.run(SHIP)
    assert b.get("/api/runs?scope=all").json() == []
    assert b.get(f"/api/runs/{theirs['id']}").status_code == 404
    assert b.get(f"/api/runs/{theirs['id']}/audit").status_code == 404
    assert b.get(f"/api/runs/{theirs['id']}/export").status_code == 404


def test_another_organizations_records_cannot_be_read_or_changed_by_id(acme, nova, admin):
    b, cid, uid = acme["admin"], nova["warehouse"], nova["users"][PM]
    assert b.get(f"/api/admin/connectors/{cid}/schema").status_code == 404
    assert b.patch(f"/api/admin/connectors/{cid}", json={"enabled": False}).status_code == 404
    assert b.delete(f"/api/admin/connectors/{cid}").status_code == 404
    assert b.post(f"/api/admin/connectors/{cid}/test").status_code == 404
    assert b.post(f"/api/admin/connectors/{cid}/primary").status_code == 400
    assert b.get(f"/api/admin/dictionary/{cid}").status_code == 404
    assert b.patch(f"/api/admin/users/{uid}", json={"status": "disabled"}).status_code == 404
    assert b.post(f"/api/admin/users/{uid}/send-link").status_code == 404
    assert b.get(f"/api/admin/users/{uid}/preview").status_code == 404
    metric = admin.get("/api/admin/metrics").json()["areas"][0]["metrics"][0]
    assert b.patch(f"/api/admin/metrics/{metric['id']}", json={"definition": "changed by someone else"}).status_code == 400
    assert b.delete(f"/api/admin/metrics/{metric['id']}").status_code == 400
    after = admin.get("/api/admin/metrics").json()["areas"][0]["metrics"][0]
    assert after["definition"] == metric["definition"]


def test_metric_area_names_and_audit_logs_are_per_organization(acme, admin):
    b = acme["admin"]
    for who in (admin, b):
        r = who.post("/api/admin/metrics/areas", json={"name": "Retention"})
        assert r.status_code == 200, r.text
        assert who.delete(f"/api/admin/metrics/areas/{r.json()['id']}").status_code == 200
    seen_by_b = {e["user_email"] for e in b.get("/api/admin/audit?limit=200").json()["items"] if e["user_email"]}
    assert seen_by_b <= {"ada@acme.test", STAFF}
    seen_by_a = {e["user_email"] for e in admin.get("/api/admin/audit?limit=200").json()["items"] if e["user_email"]}
    assert "ada@acme.test" not in seen_by_a
    assert admin.get("/api/admin/audit/verify").json()["ok"]


def test_an_analysis_in_a_new_organization_uses_its_own_sources(acme):
    d = acme["admin"].run(SHIP)
    assert d["status"] == "done", d["error"]
    trail = acme["admin"].get(f"/api/runs/{d['id']}/audit").json()["items"]
    assert trail and all(e["user_email"] in ("ada@acme.test", None) for e in trail)


def test_an_organization_without_sources_cannot_reach_anyone_elses(server, staff):
    r = staff.post("/api/internal/orgs", json={"name": "Empty Co", "admin_name": "Eve", "admin_email": "eve@empty.test"})
    assert r.status_code == 200, r.text
    web = Api(server)
    web.post("/api/auth/set-password", json={"token": emailed_token("eve@empty.test"), "password": PW})
    eve = Api(server, "eve@empty.test")
    assert not any(eve.get("/api/me").json()["sources"].values())
    assert eve.get("/api/admin/connectors").json()["connectors"] == []
    d = eve.run(SHIP)
    assert d["status"] == "failed" and "No data source" in d["error"]
    assert staff.post("/api/internal/orgs", json={"name": "empty co"}).status_code == 400      # name taken


# ------------------------------------------------------------------ who can reach the internal panel

@pytest.mark.parametrize("path", ["/api/internal/orgs", "/api/internal/team", "/api/internal/prompts",
                                  "/api/internal/traces", "/api/internal/spike"])
def test_only_the_internal_team_can_use_the_internal_api(server, admin, pm, staff, path):
    assert httpx.get(server + path).status_code == 401
    assert admin.get(path).status_code == 404 and pm.get(path).status_code == 404
    assert staff.get(path).status_code == 200


def test_internal_team_has_no_access_inside_an_organization(staff):
    me = staff.get("/api/config").json()["user"]
    assert me["internal"] and me["permissions"] == [] and me["org"] is None
    for path in ("/api/runs", "/api/me", "/api/admin/users", "/api/admin/connectors", "/api/admin/audit"):
        assert staff.get(path).status_code == 403, path


def test_a_customer_admin_cannot_make_an_internal_user(admin, staff):
    r = admin.post("/api/admin/users", json={"email": "sneak@example.com", "name": "S", "role": "internal"})
    assert r.status_code == 400
    assert "sneak@example.com" not in {u["email"] for u in staff.get("/api/internal/team").json()["users"]}


def test_team_members_are_invited_the_same_way(server, staff):
    r = staff.post("/api/internal/team", json={"name": "Sol", "email": "sol@neocortex.test"})
    assert r.status_code == 200 and r.json()["status"] == "invited"
    web = Api(server)
    web.post("/api/auth/set-password", json={"token": emailed_token("sol@neocortex.test"), "password": PW})
    sol = Api(server, "sol@neocortex.test")
    assert sol.get("/api/internal/orgs").status_code == 200
    me = next(u for u in staff.get("/api/internal/team").json()["users"] if u["email"] == STAFF)
    assert staff.patch(f"/api/internal/team/{me['id']}", json={"status": "disabled"}).status_code == 400   # yourself
    assert staff.patch(f"/api/internal/team/{r.json()['id']}", json={"status": "disabled"}).status_code == 200
    assert sol.get("/api/internal/orgs").status_code == 401


# ------------------------------------------------------------------ invitations and password links

def test_invited_person_has_no_password_until_they_set_one(server, admin):
    r = admin.post("/api/admin/users", json={"email": "ivy@example.com", "name": "Ivy", "role": "pm",
                                             "password": "Ignored-Passw0rd-1"})      # admins cannot choose it
    u = r.json()
    assert r.status_code == 200 and u["status"] == "invited"
    assert u["invite"]["delivery"] == "outbox" and "/set-password#token=" in u["invite"]["link"]
    assert login(server, "ivy@example.com", "Ignored-Passw0rd-1") == 401
    token = emailed_token("ivy@example.com")
    web = Api(server)
    assert web.post("/api/auth/link", json={"token": token}).json() == {"email": "ivy@example.com", "name": "Ivy",
                                                                       "purpose": "invite"}
    assert web.post("/api/auth/set-password", json={"token": token, "password": "weak"}).status_code == 400
    assert web.post("/api/auth/set-password", json={"token": token, "password": PW}).status_code == 200   # still usable
    assert web.post("/api/auth/set-password", json={"token": token, "password": NEW_PW}).status_code == 400   # once only
    assert login(server, "ivy@example.com", PW) == 200
    again = admin.post(f"/api/admin/users/{u['id']}/send-link").json()
    assert again == {"delivery": "outbox"}             # the reset link of a live account is never shown to anyone
    emailed_token("ivy@example.com")


def test_sending_an_invitation_again_replaces_the_old_link(server, admin):
    u = admin.post("/api/admin/users", json={"email": "ned@example.com", "name": "Ned", "role": "pm"}).json()
    first = emailed_token("ned@example.com")
    admin.post(f"/api/admin/users/{u['id']}/send-link")
    second = emailed_token("ned@example.com")
    web = Api(server)
    assert web.post("/api/auth/link", json={"token": first}).status_code == 400
    assert web.post("/api/auth/link", json={"token": second}).status_code == 200
    assert admin.patch(f"/api/admin/users/{u['id']}", json={"status": "disabled"}).status_code == 200
    assert web.post("/api/auth/link", json={"token": second}).status_code == 400          # disabling kills the link
    assert admin.post(f"/api/admin/users/{u['id']}/send-link").status_code == 400
    back = admin.patch(f"/api/admin/users/{u['id']}", json={"status": "active"}).json()
    assert back["status"] == "invited"                                                    # never set a password


def test_forgot_password(server, admin):
    _, fay = join(server, admin, "fay@example.com", "Fay", "pm")
    web = Api(server)
    known = web.post("/api/auth/forgot", json={"email": "FAY@example.com "}).json()
    unknown = web.post("/api/auth/forgot", json={"email": "nobody@example.com"}).json()
    assert known == unknown and known["ok"]                        # the answer gives nothing away
    token = emailed_token("fay@example.com")
    assert "link" not in known and mail_count("nobody@example.com") == 0
    assert login(server, "fay@example.com", PW) == 200             # asking changes nothing
    assert web.post("/api/auth/set-password", json={"token": token, "password": NEW_PW}).status_code == 200
    assert fay.get("/api/me").status_code == 401                   # old sessions end
    assert login(server, "fay@example.com", PW) == 401 and login(server, "fay@example.com", NEW_PW) == 200
    assert web.post("/api/auth/forgot", json={"email": "not an email"}).status_code == 400


def test_forgot_password_stops_emailing_after_a_few_requests(server, admin):
    join(server, admin, "max@example.com", "Max", "pm")
    web = Api(server)
    for _ in range(6):
        assert web.post("/api/auth/forgot", json={"email": "max@example.com"}).status_code == 200
    time.sleep(1)
    assert mail_count("max@example.com") == 3


def test_an_expired_link_does_not_work():
    u = accounts.create("old@example.com", "Old", org_id=appdb.get_setting("default_org"), role="pm")
    token = accounts.issue_token(u["id"], "reset")
    assert accounts.lookup(token)
    with appdb.engine().begin() as c:
        c.execute(update(appdb.auth_tokens).where(appdb.auth_tokens.c.user_id == u["id"]).values(
            expires_at=datetime.now(timezone.utc) - timedelta(minutes=1)))
    assert accounts.lookup(token) is None
    with pytest.raises(accounts.AccountError):
        accounts.set_password(token, NEW_PW)
    assert appdb.get_one(appdb.auth_tokens, token_hash=token) is None          # only a hash is ever stored


def test_links_are_never_built_from_an_unknown_host(monkeypatch):
    with pytest.raises(accounts.AccountError):
        accounts.base_url("http://evil.example/")
    assert accounts.base_url("http://127.0.0.1:8000/") == "http://127.0.0.1:8000"
    object.__setattr__(settings, "public_base_url", "https://app.example.com")
    try:
        assert accounts.base_url("http://evil.example/") == "https://app.example.com"
    finally:
        object.__setattr__(settings, "public_base_url", "")


def test_mail_goes_to_the_email_api_when_a_key_is_set(monkeypatch):
    sent = []

    def handler(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200 if "ok@" in sent[-1]["to"][0] else 403, json={})

    monkeypatch.setattr(mailer, "http", lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    object.__setattr__(settings, "resend_api_key", "test-key")
    try:
        assert mailer.mode() == "resend"
        assert mailer.send("ok@example.com", "Hello", "Body") == "sent"
        assert mailer.send("no@example.com", "Hello", "Body") == "failed"
        assert sent[0]["subject"] == "Hello" and sent[0]["text"] == "Body"
    finally:
        object.__setattr__(settings, "resend_api_key", "")
    assert mailer.mode() == "outbox"


# ------------------------------------------------------------------ prompts

def test_an_edited_prompt_is_used_by_the_next_analysis_and_can_be_undone(staff, pm, admin):
    lead = next(p for p in staff.get("/api/internal/prompts").json()["prompts"] if p["key"] == "lead")
    assert lead["version"] == 0 and lead["body"] == lead["default"]
    edited = lead["body"] + "\n- Prefer the sources that hold customer words when the claim is about confusion."
    r = staff.put("/api/internal/prompts/lead", json={"body": edited, "note": "voice first", "base_version": 0})
    assert r.status_code == 200 and r.json()["version"] == 1
    try:
        stale = staff.put("/api/internal/prompts/lead", json={"body": edited + " more", "base_version": 0})
        assert stale.status_code == 409
        d = pm.run(SHIP)
        assert d["status"] == "done", d["error"]
        row = next(x for x in staff.get("/api/internal/traces").json()["runs"] if x["id"] == d["id"])
        assert row["prompts"] == "lead v1" and row["org"] == "NovaCart" and row["coverage"] == 1.0
    finally:
        assert staff.post("/api/internal/prompts/lead/use", json={"version": 0, "base_version": 1}).status_code == 200
    now = next(p for p in staff.get("/api/internal/prompts").json()["prompts"] if p["key"] == "lead")
    assert now["version"] == 0 and now["body"] == lead["default"]
    assert [v["version"] for v in staff.get("/api/internal/prompts/lead/history").json()["versions"]] == [1]


def test_prompt_placeholders_and_size_are_checked(staff):
    def save(key, body):
        return staff.put(f"/api/internal/prompts/{key}", json={"body": body, "base_version": 0})
    assert save("planner", "You plan the analysis but forgot the list of metrics.").status_code == 400
    assert save("lead", "too short").status_code == 400
    assert save("lead", "x" * 20_000).status_code == 400
    assert save("nope", "A prompt that belongs to no agent at all.").status_code == 404


# ------------------------------------------------------------------ traces moved out of the customer view

def test_customers_get_no_traces_or_evals(pm, admin, staff):
    d = pm.run(SHIP)
    assert not {"trace_url", "prompt_versions", "share_content", "synthetic"} & set(d)
    assert "langfuse_host" not in admin.get("/api/config").json()
    assert pm.get(f"/api/runs/{d['id']}/score").status_code == 404
    assert admin.get("/api/admin/spike").status_code == 404
    t = staff.get("/api/internal/traces").json()
    assert t["summary"]["analyses"] >= 1 and any(r["id"] == d["id"] and r["checkable"] for r in t["runs"])


# ------------------------------------------------------------------ upgrading a database from before organizations

OLD_SCHEMA = [
    """CREATE TABLE users (id VARCHAR(32) PRIMARY KEY, email VARCHAR(255) UNIQUE NOT NULL, name VARCHAR(120) NOT NULL,
       role VARCHAR(20) NOT NULL, password_hash VARCHAR(300), status VARCHAR(20) NOT NULL, policy_json TEXT NOT NULL,
       identities_json TEXT NOT NULL, created_at DATETIME, last_login_at DATETIME)""",
    """CREATE TABLE metric_areas (id VARCHAR(32) NOT NULL, name VARCHAR(80) NOT NULL, description TEXT NOT NULL,
       position INTEGER NOT NULL, created_at DATETIME, created_by VARCHAR(255), PRIMARY KEY (id), UNIQUE (name))""",
    "CREATE TABLE app_settings (key VARCHAR(80) PRIMARY KEY, value TEXT NOT NULL)",
    "INSERT INTO users VALUES ('u1','boss@old.test','Boss','admin',NULL,'active','{}','{}',NULL,NULL)",
    "INSERT INTO metric_areas VALUES ('a1','Product','',1,NULL,'system')",
    "INSERT INTO app_settings VALUES ('primary_sql','c9')",
]

UPGRADE = """
import json
from app import appdb, audit, orgs, tenancy
appdb.init()
oid = orgs.ensure_default("Old Co")
appdb.init(); assert orgs.ensure_default("Again") == oid          # running it twice changes nothing
audit.record("user.update", user={"id": "u1", "email": "boss@old.test", "org_id": oid}, resource="x", decision="allow")
with tenancy.use(oid):
    seen = audit.query(limit=10)["total"]
other = orgs.create("New Co", "test")["id"]
from app import knowledge
with tenancy.use(other):
    area = knowledge.create_area("Product", "", "test")["name"]   # the same name in another organization
    seen_by_other = audit.query(limit=10)["total"]
print(json.dumps({"org": orgs.get(oid)["name"], "user_org": appdb.get_one(appdb.users, id="u1")["org_id"] == oid,
    "area_org": appdb.get_one(appdb.metric_areas, id="a1")["org_id"] == oid, "area": area,
    "primary": appdb.get_setting("primary_sql:" + oid), "seen": seen, "seen_by_other": seen_by_other,
    "chain": audit.verify()["ok"]}))
"""


def test_an_older_database_moves_into_one_organization(tmp_path):
    from app import audit
    old = tmp_path / "old.db"
    engine = create_engine(f"sqlite:///{old.as_posix()}")
    appdb.audit_log.to_metadata(__import__("sqlalchemy").MetaData()).create(engine)
    ts = datetime(2026, 1, 1, tzinfo=timezone.utc)
    with engine.begin() as c:
        c.execute(text("ALTER TABLE audit_log DROP COLUMN org_id"))
        for sql in OLD_SCHEMA:
            c.execute(text(sql))
        h = audit._digest(audit.GENESIS, ts.isoformat(), "system", None, None, None, "old.entry", "r", "info", "{}")
        c.execute(text("INSERT INTO audit_log (ts, actor_type, action, resource, decision, detail_json, prev_hash, hash) "
                       "VALUES (:ts, 'system', 'old.entry', 'r', 'info', '{}', :p, :h)"),
                  {"ts": ts.replace(tzinfo=None).isoformat(sep=" "), "p": audit.GENESIS, "h": h})
    engine.dispose()
    env = {**os.environ, "APP_DATABASE_URL": f"sqlite:///{old.as_posix()}"}
    p = subprocess.run([sys.executable, "-c", UPGRADE], cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr
    got = json.loads(p.stdout.strip().splitlines()[-1])
    assert got == {"org": "Old Co", "user_org": True, "area_org": True, "area": "Product", "primary": "c9",
                   "seen": 2, "seen_by_other": 0, "chain": True}
