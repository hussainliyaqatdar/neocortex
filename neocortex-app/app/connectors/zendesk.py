"""Zendesk (support). OAuth authorization code with PKCE, read scope, REST search.

Only the ticket fields chosen on the connector are ever returned (default deny, FR-C3). Requester, assignee
and comment authors are never read. Text is redacted by the gateway before a model sees it."""
from __future__ import annotations

import re

from .. import oauth
from .base import ConnectorError, Field
from .oauth_base import OAuthConnector

TICKET_FIELDS = ("subject", "description", "status", "priority", "tags")
_SUBDOMAIN = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")


class Zendesk(OAuthConnector):
    kind = "zendesk"
    label = "Zendesk"
    category = "support"
    backing = "rest"
    description = "Support tickets: search, status, priority, tags and text. Sign in with OAuth."
    fields = (
        Field("subdomain", "Subdomain", required=True, help="The first part of yourcompany.zendesk.com"),
        Field("client_id", "OAuth client identifier", required=True),
        Field("client_secret", "OAuth client secret", secret=True, required=True),
        Field("ticket_fields", "Ticket fields agents may read", default=", ".join(TICKET_FIELDS),
              help=f"Any of: {', '.join(TICKET_FIELDS)}. Everything else stays hidden."),
    )

    @classmethod
    def clean(cls, config):
        sub = str(config.get("subdomain") or "").strip().lower()
        sub = re.sub(r"^https?://", "", sub).split("/")[0].removesuffix(".zendesk.com")
        if sub and not _SUBDOMAIN.match(sub):
            raise ConnectorError("Enter only the Zendesk subdomain, for example yourcompany.")
        raw = config.get("ticket_fields")
        chosen = [f.strip().lower() for f in str(raw if raw is not None else ", ".join(TICKET_FIELDS)).split(",") if f.strip()]
        bad = [f for f in chosen if f not in TICKET_FIELDS]
        if bad:
            raise ConnectorError(f"Unknown ticket field(s): {', '.join(bad)}.")
        return {**config, "subdomain": sub, "ticket_fields": ", ".join(chosen)}

    def _base(self) -> str:
        sub = str(self.config.get("subdomain") or "")
        if not _SUBDOMAIN.match(sub):
            raise ConnectorError("Enter the Zendesk subdomain and save.")
        return f"https://{sub}.zendesk.com"

    def oauth_spec(self) -> oauth.OAuthSpec:
        b = self._base()
        return oauth.OAuthSpec(grant="authorization_code", authorize_url=f"{b}/oauth/authorizations/new",
                               token_url=f"{b}/oauth/tokens", revoke_url=f"{b}/api/v2/oauth/tokens/current",
                               revoke_style="bearer_delete", scope="read", client_auth="post")

    def setup_help(self):
        return ["In Zendesk Admin Center, open Apps and integrations, APIs, OAuth clients, and add a client.",
                "Set Client kind to Confidential and add the redirect URL shown below.",
                "Copy its identifier and secret here, save, then choose Connect. The scope asked for is read."]

    def probe(self) -> str:
        data = self.get_json(f"{self._base()}/api/v2/search/count.json", params={"query": "type:ticket"})
        return f"Connected. {data.get('count', 0)} ticket(s) visible to this account."

    def search_tickets(self, keywords: list[str], since: str | None, limit: int) -> dict:
        """Zendesk joins words with AND, so each keyword is its own search and the results are merged."""
        fields = [f.strip() for f in str(self.config.get("ticket_fields") or "").split(",") if f.strip()]
        if since and not re.match(r"^\d{4}-\d{2}-\d{2}$", since):
            raise ConnectorError("since must be a date written YYYY-MM-DD.")
        words = [w for w in (re.sub(r'["\\:<>]', " ", k).strip() for k in keywords) if w][:5]
        if not words:
            raise ConnectorError("Give at least one keyword.")
        counts, tickets = {}, {}
        for w in words:
            query = f'type:ticket "{w}"' + (f" created>{since}" if since else "")
            data = self.get_json(f"{self._base()}/api/v2/search.json",
                                 params={"query": query, "per_page": limit, "sort_by": "created_at", "sort_order": "desc"})
            counts[w] = int(data.get("count") or 0)
            for t in data.get("results") or []:
                tickets.setdefault(t.get("id"), t)
        out = []
        for t in sorted(tickets.values(), key=lambda x: str(x.get("created_at")), reverse=True)[:limit]:
            item = {"ticket_id": t.get("id"), "created_at": str(t.get("created_at") or "")[:10]}
            for f in fields:
                v = t.get(f)
                item[f] = str(v)[:600] if f == "description" and v else v
            out.append(item)
        return {"fields": ["ticket_id", "created_at", *fields], "results": out, "matched_by_keyword": counts}
