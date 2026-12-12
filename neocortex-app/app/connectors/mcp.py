"""Clickstream connectors that use the vendor's hosted MCP server, which is where Mixpanel and Amplitude
offer OAuth. (Their REST query APIs take static keys or service accounts instead.)

The vendors' servers also offer tools that create, change and delete things, and tools that read individual
user profiles. NeoCortex only ever calls the read tools listed on each class. A tool that is not on the
list is invisible to agents and refused by the gateway, including tools the vendor adds later."""
from __future__ import annotations

import json
import re

import httpx

from .. import oauth
from .base import ConnectorError, Field
from .oauth_base import MAX_BYTES, OAuthConnector

PROTOCOL_VERSION = "2025-06-18"


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


class _Session:
    """A minimal MCP client for the Streamable HTTP transport: initialize, list tools, call a tool."""

    def __init__(self, conn: "McpConnector"):
        self.conn, self.url = conn, conn.server_url()
        self.session_id: str | None = None
        self.next_id = 0

    def _post(self, message: dict) -> dict | None:
        want = message.get("id")
        for attempt in (0, 1):
            headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json",
                       "Authorization": f"Bearer {oauth.access_token(self.conn, force=attempt == 1)}"}
            if self.session_id:
                headers["Mcp-Session-Id"] = self.session_id
                headers["MCP-Protocol-Version"] = PROTOCOL_VERSION
            try:
                with oauth.http() as c, c.stream("POST", self.url, json=message, headers=headers) as r:
                    if r.status_code == 401 and attempt == 0:
                        continue
                    if r.status_code in (401, 403):
                        raise ConnectorError(f"{self.conn.label} refused access (HTTP {r.status_code}). Check this "
                                             "account's permissions, or ask an admin to allow MCP access.")
                    if r.status_code == 429:
                        raise ConnectorError(f"{self.conn.label} is rate limiting. Try again later.")
                    if r.status_code >= 300:
                        raise ConnectorError(f"{self.conn.label} returned HTTP {r.status_code}.")
                    self.session_id = r.headers.get("mcp-session-id") or self.session_id
                    if want is None:
                        return None
                    return self._read(r, want)
            except httpx.HTTPError as e:
                raise ConnectorError(f"Could not reach {self.conn.label}.") from e
        raise ConnectorError(f"{self.conn.label} refused access. Reconnect.")

    def _read(self, r: httpx.Response, want: int) -> dict:
        size = 0
        if "text/event-stream" in r.headers.get("content-type", ""):
            data: list[str] = []
            for line in r.iter_lines():
                size += len(line)
                if size > MAX_BYTES:
                    break
                if line.startswith("data:"):
                    data.append(line[5:].lstrip())
                    continue
                if not line and data:
                    msg = _parse("\n".join(data))
                    data = []
                    if msg.get("id") == want:
                        return msg
            msg = _parse("\n".join(data)) if data else {}
            if msg.get("id") == want:
                return msg
        else:
            body = r.read()
            if len(body) <= MAX_BYTES:
                msg = _parse(body.decode("utf-8", "replace"))
                if msg.get("id") == want:
                    return msg
        raise ConnectorError(f"{self.conn.label} sent no usable reply.")

    def rpc(self, method: str, params: dict | None = None) -> dict:
        self.next_id += 1
        msg = self._post({"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params or {}})
        if "error" in msg:
            raise ConnectorError(f"{self.conn.label}: {str((msg['error'] or {}).get('message', 'request failed'))[:200]}")
        return msg.get("result") or {}

    def open(self) -> "_Session":
        self.rpc("initialize", {"protocolVersion": PROTOCOL_VERSION, "capabilities": {},
                                "clientInfo": {"name": "NeoCortex", "version": "1.0"}})
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return self


def _parse(text: str) -> dict:
    try:
        out = json.loads(text)
    except ValueError:
        return {}
    return out if isinstance(out, dict) else {}


class McpConnector(OAuthConnector):
    category = "clickstream"
    backing = "mcp"
    REGIONS: dict[str, dict] = {}
    READ_TOOLS: tuple[str, ...] = ()
    SCOPE = ""

    def _region(self) -> dict:
        return self.REGIONS.get(self.config.get("region") or "US") or self.REGIONS["US"]

    def server_url(self) -> str:
        return self._region()["server"]

    def oauth_spec(self) -> oauth.OAuthSpec:
        r = self._region()
        return oauth.OAuthSpec(grant="authorization_code", authorize_url=r["authorize"], token_url=r["token"],
                               registration_url=r["register"], revoke_url=r.get("revoke", ""), revoke_style="rfc7009",
                               scope=self.SCOPE, client_auth="post", resource=r["server"])

    def _all_tools(self, session: _Session) -> list[dict]:
        tools, cursor = [], None
        for _ in range(10):
            res = session.rpc("tools/list", {"cursor": cursor} if cursor else {})
            tools += res.get("tools") or []
            cursor = res.get("nextCursor")
            if not cursor:
                break
        return tools

    def _allowed(self, tool: dict) -> bool:
        allowed = {_norm(n) for n in self.READ_TOOLS}
        # even a listed tool is dropped if the server itself says it can change things
        return _norm(str(tool.get("name", ""))) in allowed and (tool.get("annotations") or {}).get("readOnlyHint") is not False

    def read_tools(self) -> list[dict]:
        session = _Session(self).open()
        return [{"name": t["name"], "description": str(t.get("description", ""))[:600],
                 "input_schema": t.get("inputSchema") or {}}
                for t in self._all_tools(session) if self._allowed(t)]

    def call_tool(self, name: str, arguments: dict) -> dict:
        session = _Session(self).open()
        match = next((t for t in self._all_tools(session) if t.get("name") == name and self._allowed(t)), None)
        if not match:
            raise ConnectorError(f"'{name}' is not one of the read-only tools NeoCortex may call.")
        res = session.rpc("tools/call", {"name": name, "arguments": arguments})
        text = "\n".join(c.get("text", "") for c in res.get("content") or [] if c.get("type") == "text")
        if not text and res.get("structuredContent") is not None:
            text = json.dumps(res["structuredContent"])
        if res.get("isError"):
            raise ConnectorError(f"{self.label}: {text[:300] or 'the tool failed'}")
        return {"text": text}

    def probe(self) -> str:
        tools = self.read_tools()
        if not tools:
            raise ConnectorError(f"Signed in, but {self.label} offered none of the read tools NeoCortex uses.")
        return f"Connected. {len(tools)} read-only tool(s) available. Tools that change data are never called."


def _region_field(options: tuple[str, ...]) -> Field:
    return Field("region", "Data residency", type="select", options=options, default="US",
                 help="Where your project's data is stored.")


def _mixpanel(mcp_host: str, auth_host: str) -> dict:
    return {"server": f"https://{mcp_host}/mcp", "authorize": f"https://{auth_host}/oauth/authorize",
            "token": f"https://{auth_host}/oauth/token/", "register": f"https://{auth_host}/oauth/mcp/register/"}


def _amplitude(host: str) -> dict:
    return {"server": f"https://{host}/mcp", "authorize": f"https://{host}/authorize", "token": f"https://{host}/token",
            "register": f"https://{host}/register", "revoke": f"https://{host}/revoke"}


class Mixpanel(McpConnector):
    kind = "mixpanel"
    label = "Mixpanel"
    description = "Product analytics events, funnels and retention through Mixpanel's MCP server. Sign in with OAuth."
    REGIONS = {"US": _mixpanel("mcp.mixpanel.com", "mixpanel.com"),
               "EU": _mixpanel("mcp-eu.mixpanel.com", "eu.mixpanel.com"),
               "IN": _mixpanel("mcp-in.mixpanel.com", "in.mixpanel.com")}
    SCOPE = "projects analysis events insights segmentation retention data:read funnels flows data_definitions"
    READ_TOOLS = ("Run-Query", "Get-Query-Schema", "Get-Report", "List-Dashboards", "Get-Dashboard",
                  "Get-Business-Context", "Get-Projects", "Get-Events", "List-Properties", "Get-Property-Values",
                  "Search-Entities", "Get-Issues", "List-Cohorts", "Get-Cohort", "List-Metrics", "Get-Metric")
    fields = (_region_field(("US", "EU", "IN")),)

    def setup_help(self):
        return ["In Mixpanel, an organisation admin turns on MCP under Settings, Org, AI Settings.",
                "Choose Connect and sign in as someone with access to the project. NeoCortex registers itself, "
                "so there is no client ID to create.",
                "The connection sees what that person can see. Use an account with read-only project access."]


class Amplitude(McpConnector):
    kind = "amplitude"
    label = "Amplitude"
    description = "Product analytics events, funnels and retention through Amplitude's MCP server. Sign in with OAuth."
    REGIONS = {"US": _amplitude("mcp.amplitude.com"), "EU": _amplitude("mcp.eu.amplitude.com")}
    SCOPE = "all:read offline_access"
    READ_TOOLS = ("get_amplitude_context", "search_amp_entities", "query_amplitude_data", "get_amplitude_charts",
                  "search_amp_data_taxonomy", "get_amp_taxonomy", "get_group_types", "use_amplitude_ai_feedback")
    fields = (_region_field(("US", "EU")),)

    def setup_help(self):
        return ["MCP is on by default in Amplitude. An admin can control it under Settings, Content Access.",
                "Choose Connect and sign in to one organisation. NeoCortex asks for read access only and "
                "registers itself, so there is no client ID to create.",
                "Amplitude may limit MCP access by plan. Check yours if sign-in is refused."]
