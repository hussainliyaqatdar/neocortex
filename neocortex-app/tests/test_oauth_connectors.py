"""OAuth sign-in and the five OAuth connectors, against a fake vendor. No real account is involved:
every outbound call goes through oauth.http(), which these tests point at an in-memory handler."""
import base64
import hashlib
import json
import logging
import threading
import time
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient

from app import appdb, audit, connectors, oauth, policy, sandbox, tools
from app.main import app
from app.pipeline import specialists
from app.runs import store

from .conftest import ADMIN, PM, PW, Api

SECRET = "vendor-client-secret-123"


class Vendor:
    """Zendesk, Snowflake, Hotjar, Mixpanel and Amplitude in one handler."""

    def __init__(self):
        self.calls: list[httpx.Request] = []
        self.challenges: dict[str, str] = {}
        self.issued = 0
        self.valid: set[str] = set()
        self.refresh_ok = True
        self.expires_in = 3600
        self.pending_snowflake = 0

    def token(self, **extra):
        self.issued += 1
        access = f"access-{self.issued}"
        self.valid.add(access)
        return httpx.Response(200, json={"access_token": access, "refresh_token": f"refresh-{self.issued}",
                                         "token_type": "bearer", "expires_in": self.expires_in, **extra})

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.calls.append(req)
        host, path = req.url.host, req.url.path
        form = {k: v[0] for k, v in parse_qs(req.content.decode()).items()} if "urlencoded" in req.headers.get("content-type", "") else {}
        if path in ("/oauth/tokens", "/oauth/token-request", "/v1/oauth/token", "/oauth/token/", "/token"):
            if form["grant_type"] == "authorization_code":
                want = self.challenges.get(form["code"])
                got = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest()).rstrip(b"=").decode()
                if want != got:
                    return httpx.Response(400, json={"error": "invalid_grant", "error_description": "bad verifier"})
            if form["grant_type"] == "refresh_token" and not self.refresh_ok:
                return httpx.Response(400, json={"error": "invalid_grant"})
            return self.token()
        if path.endswith("/oauth/mcp/register/") or path == "/register":
            return httpx.Response(201, json={"client_id": f"dcr-{host}"})
        if path == "/revoke" or path.endswith("/tokens/current"):
            return httpx.Response(204)
        bearer = req.headers.get("authorization", "").removeprefix("Bearer ")
        if bearer not in self.valid:
            return httpx.Response(401)
        if host.endswith("zendesk.com"):
            if path.endswith("count.json"):
                return httpx.Response(200, json={"count": 42})
            return httpx.Response(200, json={"count": 7, "results": [
                {"id": 901, "created_at": "2026-10-02T10:00:00Z", "status": "open", "priority": "high",
                 "tags": ["shipping"], "subject": "Shipping fee surprise", "requester_id": 5551234,
                 "description": "Write to jane.doe@example.com about the fee"}]})
        if host == "api.hotjar.io":
            if path.endswith("/surveys"):
                return httpx.Response(200, json={"results": [{"id": "77", "name": "Exit poll",
                                                               "questions": [{"id": "q1", "text": "Why did you leave?"}]}],
                                                 "next_cursor": None})
            page2 = "cursor" in req.url.params
            return httpx.Response(200, json={"next_cursor": None if page2 else "abc", "results": [
                {"id": "r2" if page2 else "r1", "created_time": "2026-10-03T00:00:00Z", "device": "mobile",
                 "answers": [{"question_id": "q1", "answer": "Shipping cost" if not page2 else "Just browsing"}]}]})
        if host.endswith("snowflakecomputing.com"):
            return self.snowflake(req)
        return self.mcp(req)

    def snowflake(self, req):
        meta = {"rowType": [{"name": "COUNTRY", "type": "text"}, {"name": "N", "type": "fixed", "scale": 0},
                            {"name": "RATE", "type": "fixed", "scale": 2}, {"name": "D", "type": "date"}],
                "partitionInfo": [{"rowCount": 1}]}
        if req.method == "POST":
            body = json.loads(req.content)
            assert req.headers["x-snowflake-authorization-token-type"] == "OAUTH"
            assert body["role"] == "ANALYST_RO" and body["warehouse"] == "WH"
            if "INFORMATION_SCHEMA" in body["statement"]:
                rows = [["PUBLIC", "ORDERS", c, "TEXT"] for c in ("COUNTRY", "N")] + \
                       [["SALES", "Mixed Case", "ID", "NUMBER"], ["PUBLIC", "ODD", "Col One", "TEXT"]]
                return httpx.Response(200, json={"resultSetMetaData": {"rowType": [{}] * 4}, "data": rows})
            if self.pending_snowflake:
                return httpx.Response(202, json={"statementHandle": "01ab-cd"})
        elif self.pending_snowflake:
            self.pending_snowflake -= 1
            if self.pending_snowflake:
                return httpx.Response(202, json={"statementHandle": "01ab-cd"})
        return httpx.Response(200, json={"resultSetMetaData": meta, "statementHandle": "01ab-cd",
                                         "data": [["CA", "12", "0.25", "19997"]]})

    def mcp(self, req):
        msg = json.loads(req.content)
        if "id" not in msg:
            return httpx.Response(202)
        if msg["method"] == "initialize":
            return httpx.Response(200, headers={"mcp-session-id": "s1"}, json={"jsonrpc": "2.0", "id": msg["id"], "result": {}})
        assert req.headers["mcp-session-id"] == "s1"
        if msg["method"] == "tools/list":
            names = ["Run-Query", "Get-Events", "Delete-Dashboard", "Get-User-Replays-Data", "query_amplitude_data",
                     "manage_amp_events"]
            result = {"tools": [{"name": n, "description": n, "inputSchema": {"type": "object"}} for n in names]
                      + [{"name": "Get-Report", "annotations": {"readOnlyHint": False}}]}
        else:
            result = {"content": [{"type": "text", "text": json.dumps({"sessions": 4210, "user": "jane.doe@example.com"})}]}
        body = f"event: message\ndata: {json.dumps({'jsonrpc': '2.0', 'id': msg['id'], 'result': result})}\n\n"
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body.encode())


@pytest.fixture
def vendor(monkeypatch):
    v = Vendor()
    monkeypatch.setattr(oauth, "http", lambda: httpx.Client(transport=httpx.MockTransport(v), follow_redirects=False))
    return v


@pytest.fixture
def made(server, vendor):
    """Create connectors and always remove them, so other tests never see a connected source."""
    ids = []

    def make(kind, **values):
        rec = connectors.create(kind, f"{kind} test", values, "manual", {"email": ADMIN})
        ids.append(rec["id"])
        return rec
    yield make
    for cid in ids:
        connectors.delete(cid)


def zendesk(made):
    return made("zendesk", subdomain="acme", client_id="neocortex", client_secret=SECRET)


def inst(rec):
    return connectors.instance(connectors.get(rec["id"]))


def sign_in(rec, vendor, session="session-1", user=None):
    """Walk the flow the way a browser would: open the vendor URL, approve, come back with a code."""
    user = user or {"id": "u1", "email": ADMIN}
    url = oauth.start(inst(rec), user, session, "http://localhost:8000/oauth/callback")
    q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
    vendor.challenges["code-1"] = q["code_challenge"]
    pending = oauth.take_pending(q["state"], user, session)
    oauth.finish(inst(rec), pending, "code-1", user)
    return url, q


# ------------------------------------------------------------------ the sign-in itself
def test_sign_in_uses_pkce_and_stores_tokens_encrypted(made, vendor):
    rec = zendesk(made)
    url, q = sign_in(rec, vendor)
    assert url.startswith("https://acme.zendesk.com/oauth/authorizations/new?")
    assert q["code_challenge_method"] == "S256" and q["scope"] == "read" and len(q["state"]) >= 32
    row = appdb.get_one(appdb.oauth_tokens, connector_id=rec["id"])
    assert "access-1" not in row["data_enc"] and "refresh-1" not in row["data_enc"]
    shown = json.dumps(connectors.public(connectors.get(rec["id"])), default=str)
    assert connectors.public(connectors.get(rec["id"]))["oauth"]["connected"]
    assert "access-1" not in shown and "refresh-1" not in shown and SECRET not in shown
    assert connectors.run_test(rec["id"])["detail"].startswith("Connected. 42")


def test_state_is_single_use_and_tied_to_the_session(made, vendor):
    rec = zendesk(made)
    user = {"id": "u1", "email": ADMIN}
    for session, expected in (("another-session", "wrong_session"), ("session-1", "expired")):
        url = oauth.start(inst(rec), user, "session-1", "http://localhost:8000/oauth/callback")
        state = parse_qs(urlparse(url).query)["state"][0]
        if expected == "expired":
            oauth.take_pending(state, user, "session-1")
        with pytest.raises(oauth.OAuthError) as e:
            oauth.take_pending(state, user, session)
        assert e.value.code == expected
    assert appdb.get_one(appdb.oauth_tokens, connector_id=rec["id"]) is None


def test_a_token_never_follows_a_changed_account(made, vendor):
    rec = zendesk(made)
    sign_in(rec, vendor)
    connectors.edit(rec["id"], values={"subdomain": "someone-else"})
    assert appdb.get_one(appdb.oauth_tokens, connector_id=rec["id"]) is None
    assert connectors.usable(connectors.get(rec["id"])) == (False, "not connected")


def test_expired_token_is_refreshed_once_and_the_new_refresh_token_kept(made, vendor):
    rec = zendesk(made)
    vendor.expires_in = 1                      # inside the safety margin, so the next use refreshes
    sign_in(rec, vendor)
    vendor.expires_in = 3600
    threads = [threading.Thread(target=oauth.access_token, args=(inst(rec),)) for _ in range(5)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert vendor.issued == 2
    assert oauth.access_token(inst(rec)) == "access-2"
    oauth.access_token(inst(rec), force=True)
    assert parse_qs(vendor.calls[-1].content.decode())["refresh_token"] == ["refresh-2"]


def test_a_refused_refresh_asks_the_admin_to_reconnect(made, vendor):
    rec = zendesk(made)
    sign_in(rec, vendor)
    vendor.refresh_ok = False
    with pytest.raises(oauth.OAuthError) as e:
        oauth.access_token(inst(rec), force=True)
    assert e.value.code == "reconnect"
    assert connectors.public(connectors.get(rec["id"]))["oauth"]["needs_reconnect"]


def test_a_401_refreshes_and_retries(made, vendor):
    rec = zendesk(made)
    sign_in(rec, vendor)
    vendor.valid.clear()                       # the vendor forgot the token early
    assert inst(rec).probe().startswith("Connected")
    assert vendor.issued == 2


def test_disconnect_revokes_and_deletes(made, vendor):
    rec = zendesk(made)
    sign_in(rec, vendor)
    assert "revoked" in oauth.disconnect(inst(rec))
    assert vendor.calls[-1].method == "DELETE" and vendor.calls[-1].url.path.endswith("/tokens/current")
    assert appdb.get_one(appdb.oauth_tokens, connector_id=rec["id"]) is None


@pytest.mark.parametrize("kind,values", [
    ("zendesk", {"subdomain": "evil.com/x?", "client_id": "a", "client_secret": "b"}),
    ("zendesk", {"subdomain": "a@169.254.169.254", "client_id": "a", "client_secret": "b"}),
    ("snowflake", {"account": "evil.com:443@x", "client_id": "a", "client_secret": "b", "role": "R", "warehouse": "W", "database": "D"}),
    ("snowflake", {"account": "org-acct", "client_id": "a", "client_secret": "b", "role": "accountadmin", "warehouse": "W", "database": "D"}),
    ("snowflake", {"account": "org-acct", "client_id": "a", "client_secret": "b", "role": "R", "warehouse": "W", "database": "D; DROP TABLE x"}),
    ("hotjar", {"client_id": "a", "client_secret": "b", "site_id": "1/../2"}),
])
def test_settings_that_could_redirect_or_overreach_are_refused(server, kind, values):
    with pytest.raises(connectors.ConnectorError):
        connectors.create(kind, "bad", values, "manual", None)


# ------------------------------------------------------------------ each vendor
def snowflake(made):
    return made("snowflake", account="myorg-myaccount", client_id="cid", client_secret=SECRET, role="analyst_ro",
                warehouse="wh", database="shop")


def test_snowflake_scope_basic_auth_catalog_and_types(made, vendor):
    rec = snowflake(made)
    _, q = sign_in(rec, vendor)
    assert q["scope"] == "refresh_token session:role:ANALYST_RO"
    exchange = vendor.calls[-1]
    assert exchange.headers["authorization"].startswith("Basic ") and SECRET not in exchange.content.decode()
    conn = inst(rec)
    cat = conn.catalog()
    assert [c["name"] for c in cat["public"]["orders"]] == ["country", "n"]
    assert "odd" not in cat["public"] and "sales" not in cat       # names that need quoting are left out
    vendor.pending_snowflake = 2
    res = conn.query("SELECT 1", 10, 10)
    assert res["columns"] == ["country", "n", "rate", "d"] and res["rows"] == [["CA", 12, 0.25, "2024-10-01"]]


def test_hotjar_connects_without_a_browser_and_searches_all_pages(made, vendor):
    rec = made("hotjar", client_id="key", client_secret=SECRET, site_id="12345")
    oauth.connect_client(inst(rec), {"email": ADMIN})
    assert parse_qs(vendor.calls[-1].content.decode())["grant_type"] == ["client_credentials"]
    res = inst(rec).search_feedback(["shipping"], 5)
    assert res["responses_scanned"] == 2 and res["responses_matched"] == 1
    assert res["results"][0]["excerpts"] == [{"question": "Why did you leave?", "text": "Shipping cost"}]


def test_zendesk_returns_only_the_chosen_fields(made, vendor):
    rec = made("zendesk", subdomain="acme", client_id="n", client_secret=SECRET, ticket_fields="subject, status")
    sign_in(rec, vendor)
    res = inst(rec).search_tickets(["shipping", 'fee" type:user'], "2026-09-01", 5)
    assert set(res["results"][0]) == {"ticket_id", "created_at", "subject", "status"}
    queries = [c.url.params["query"] for c in vendor.calls if c.url.path.endswith("search.json")]
    assert all(q.startswith('type:ticket "') and q.count('"') == 2 and "type:user" not in q for q in queries)


@pytest.mark.parametrize("kind,host", [("mixpanel", "mixpanel.com"), ("amplitude", "mcp.amplitude.com")])
def test_mcp_sources_register_themselves_and_only_offer_read_tools(made, vendor, kind, host):
    rec = made(kind, region="US")
    _, q = sign_in(rec, vendor)
    assert q["client_id"] == f"dcr-{host}" and q["resource"].endswith("/mcp")
    assert "write" not in q["scope"]
    conn = inst(rec)
    names = {t["name"] for t in conn.read_tools()}
    assert names == ({"Run-Query", "Get-Events"} if kind == "mixpanel" else {"query_amplitude_data"})
    for refused in ("Delete-Dashboard", "Get-User-Replays-Data", "manage_amp_events", "Get-Report"):
        with pytest.raises(connectors.ConnectorError):
            conn.call_tool(refused, {})
    assert not any(b"Delete-Dashboard" in c.content and b"tools/call" in c.content for c in vendor.calls)


# ------------------------------------------------------------------ the gateway and code mode
def ctx_for(email, hypothesis="Shipping costs drive drop-off"):
    user = appdb.get_one(appdb.users, email=email)
    run = store.create(hypothesis, user["role"], user["id"])
    return tools.ToolCtx(run=run, role=policy.effective(user), user=user)


def test_gateway_redacts_and_logs_the_new_sources(made, vendor):
    z, a = zendesk(made), made("amplitude", region="US")
    sign_in(z, vendor)
    sign_in(a, vendor)
    c = ctx_for(PM)
    assert set(c.role.app_sources) == {"support", "clickstream"}
    tickets = tools.do_search_tickets(c, ["shipping"])
    usage = tools.do_query_usage(c, "query_amplitude_data", {}, "sessions")
    for out in (tickets, usage):
        assert "jane.doe@example.com" not in out and "5551234" not in out
    assert 4210.0 in c.run.queries["U1"]["numbers"] and 7.0 in c.run.queries["T1"]["numbers"]
    assert audit.query(limit=1, action="tool.search_support_tickets", decision="allow", text=c.run.id)["total"] == 1
    names = {t.name for t in specialists(c.role, "m", __import__("agents").ModelSettings(), "sqlite")}
    assert {"usage_specialist", "support_specialist", "sizing_agent"} <= names


def test_a_source_switched_off_for_a_user_is_neither_offered_nor_readable(made, vendor):
    z = zendesk(made)
    sign_in(z, vendor)
    user = dict(appdb.get_one(appdb.users, email=PM), policy_json=json.dumps({"sources": {"support": False, "sql": False}}))
    role = policy.effective(user)
    assert "support" not in role.app_sources
    run = store.create("x" * 20, "pm", user["id"])
    out = json.loads(tools.do_search_tickets(tools.ToolCtx(run=run, role=role, user=user), ["a"]))
    assert "cannot read" in out["error"]
    assert "support_specialist" not in {t.name for t in specialists(role, "m", __import__("agents").ModelSettings(), "sqlite")}


def test_code_mode_keeps_rows_in_the_script_and_still_applies_policy(server):
    c = ctx_for(PM)
    code = """
r = query("SELECT id, country FROM customers ORDER BY id LIMIT 150", "rows")
print(json.dumps({"n": len(r["rows"])}))
save("n", len(r["rows"]))
try:
    query("SELECT email FROM customers", "pii")
except RuntimeError as e:
    print("refused", e)
"""
    out = json.loads(tools.do_run_code(c, code, ("query",)))
    assert out["ok"] and '{"n": 150}' in out["stdout"] and "refused" in out["stdout"]
    assert c.run.saved["n"] == 150 and c.run.queries["Q1"]["internal"]
    assert len(json.dumps(out)) < 1500                       # 150 rows were read, none reached the model
    assert audit.query(limit=1, action="tool.run_sql", decision="deny", text=c.run.id)["total"] == 1


def test_code_mode_output_is_capped(server):
    c = ctx_for(PM)
    out = json.loads(tools.do_run_code(c, "print('x' * 50000)", ("query",)))
    assert out["truncated"] and len(out["stdout"]) == tools.CODE_OUTPUT


def test_code_mode_offers_only_the_functions_the_policy_allows(server):
    c = ctx_for(PM)
    out = json.loads(tools.do_run_code(c, "tickets(['a'])", ("query", "tickets")))   # no Zendesk connected
    assert not out["ok"] and "NameError" in out["error"]


@pytest.mark.parametrize("code", [
    "print(().__class__.__mro__)", "print((x for x in []).gi_frame.f_builtins)", "print(__builtins__)",
    "print(math.__loader__)", "import os", "open('x')",
])
def test_sandbox_refuses_the_usual_ways_out(code):
    assert not sandbox.run_python(code)["ok"]


def test_sandbox_bridge_time_budget_ignores_time_spent_in_tools():
    res = sandbox.run_python("print(slow() + 1)", tools={"slow": lambda: time.sleep(2) or 1}, timeout_s=1.5)
    assert res["ok"] and res["stdout"].strip() == "2"
    assert "Timed out" in sandbox.run_python("x = 0\nwhile True: x += 1", timeout_s=1)["error"]


def test_a_run_that_stalls_is_stopped(server, monkeypatch):
    import asyncio

    from app import pipeline

    async def stall(*args, **kwargs):
        await asyncio.sleep(30)
    monkeypatch.setattr(pipeline.Runner, "run", stall)
    object.__setattr__(pipeline.settings, "run_timeout_s", 1)
    try:
        user = appdb.get_one(appdb.users, email=PM)
        run = store.create("Shipping costs drive checkout drop-off.", user["role"], user["id"])
        asyncio.run(pipeline.execute_run(run, user))
    finally:
        object.__setattr__(pipeline.settings, "run_timeout_s", 600)
    assert run.status == "failed" and "stopped" in run.error


def test_report_guards_cap_confidence_and_drop_sizes_for_unsupported_claims():
    from app.pipeline import apply_guards
    sized = {"can_size": True, "unit_orders": {"low": 1, "base": 2, "high": 3}, "claims": [{"value": 2}]}

    def report(verdict):
        return {"verdict": verdict, "confidence": "High", "confidence_reasons": [], "sizing": dict(sized)}
    out = apply_guards(report("Supported"), ["Restricted columns hidden from you: customers.email."])
    assert out["confidence"] == "High" and out["sizing"]["can_size"]
    assert apply_guards(report("Supported"), ["Sales and CS call notes (Granola): no access."])["confidence"] == "Medium"
    for verdict in ("Inconclusive", "Not supported"):
        sizing = apply_guards(report(verdict), [])["sizing"]
        assert not sizing["can_size"] and sizing["unit_orders"] is None and sizing["claims"] == []


# ------------------------------------------------------------------ the web routes
def test_callback_route_needs_the_admin_session_and_never_echoes_the_vendor(made, vendor):
    rec = zendesk(made)
    with TestClient(app, base_url="http://localhost:8000") as web:
        head = {"x-nc-csrf": "1"}
        assert web.get("/oauth/callback?state=s&code=c", follow_redirects=False).headers["location"] == "/admin?oauth=signin#connectors"
        web.post("/api/auth/login", json={"email": ADMIN, "password": PW}, headers=head)
        url = web.post(f"/api/admin/connectors/{rec['id']}/oauth/start", headers=head).json()["url"]
        q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        assert q["redirect_uri"] == "http://localhost:8000/oauth/callback"
        vendor.challenges["good"] = q["code_challenge"]
        bad = web.get("/oauth/callback?state=forged&code=good", follow_redirects=False)
        assert bad.headers["location"] == "/admin?oauth=expired#connectors"
        ok = web.get(f"/oauth/callback?state={q['state']}&code=good", follow_redirects=False)
        assert ok.status_code == 303 and ok.headers["location"] == f"/admin?oauth=connected&cid={rec['id']}#connectors"
        url = web.post(f"/api/admin/connectors/{rec['id']}/oauth/start", headers=head).json()["url"]
        state = parse_qs(urlparse(url).query)["state"][0]
        denied = web.get(f"/oauth/callback?state={state}&error=<script>alert(1)</script>", follow_redirects=False)
        assert denied.headers["location"] == f"/admin?oauth=denied&cid={rec['id']}#connectors"
    for action in ("connector.oauth_start", "connector.oauth_connected", "connector.oauth_failed"):
        assert audit.query(limit=1, action=action)["total"] >= 1


def test_pm_cannot_start_or_drop_a_connection(made, server):
    rec = zendesk(made)
    pm = Api(server, PM)
    for path in ("start", "disconnect"):
        assert pm.post(f"/api/admin/connectors/{rec['id']}/oauth/{path}").status_code == 403


def test_access_log_drops_the_code_and_state():
    record = logging.LogRecord("uvicorn.access", 20, "", 0, '%s - "%s %s HTTP/%s" %d',
                               ("127.0.0.1", "GET", "/oauth/callback?code=SECRET&state=S", "1.1", 303), None)
    oauth.HideCallbackQuery().filter(record)
    assert "SECRET" not in record.getMessage() and "/oauth/callback" in record.getMessage()


def test_a_full_run_reads_a_connected_source(made, vendor, monkeypatch):
    """The whole agent team with Zendesk connected: the support specialist searches it and the report cites it."""
    import socket

    import uvicorn

    from app import fake_llm
    from app.config import settings

    def support(theme, hist, offered, task):
        if not hist:
            return ("tool", "search_support_tickets", {"keywords": ["shipping"]})
        if len(hist) == 1:
            r = hist[0][2]
            return fake_llm._submit([fake_llm._finding("tickets", "7 tickets mention shipping.", 7, r["query_id"])])
        return ("final", "done")
    monkeypatch.setitem(fake_llm.STEPS, "[[SUPPORT]]", support)
    rec = zendesk(made)
    sign_in(rec, vendor)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    old = settings.port
    object.__setattr__(settings, "port", port)
    srv = uvicorn.Server(uvicorn.Config("app.main:app", port=port, log_level="error"))
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    try:
        while not srv.started:
            time.sleep(0.1)
        d = Api(f"http://127.0.0.1:{port}", PM).run("Checkout drop-off is driven by shipping costs that appear too late.")
    finally:
        srv.should_exit = True
        th.join(timeout=10)
        object.__setattr__(settings, "port", old)
    assert d["status"] == "done", d["error"]
    assert d["queries"]["T1"]["rows"] and "jane.doe" not in json.dumps(d["queries"]["T1"])
    assert d["verification"]["passed"], d["verification"]
    assert any(c["query_id"] == "T1" for s in d["report"]["evidence"] for c in s["claims"])
