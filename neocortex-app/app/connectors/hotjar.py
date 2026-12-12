"""Hotjar (survey and feedback responses). OAuth client credentials: there is no browser sign-in step.

The documented API covers surveys, their responses and user lookup. It does not serve session recordings,
so recordings are out of reach here. NeoCortex reads responses only and never calls user lookup."""
from __future__ import annotations

from .. import oauth
from .base import ConnectorError, Field
from .oauth_base import OAuthConnector

BASE = "https://api.hotjar.io"
MAX_SURVEYS, MAX_PAGES, PAGE = 10, 3, 100


class Hotjar(OAuthConnector):
    kind = "hotjar"
    label = "Hotjar"
    category = "recordings"
    backing = "rest"
    auth = "oauth_client"
    description = "Survey and feedback responses. Connects with OAuth client credentials."
    fields = (
        Field("client_id", "Client ID", required=True),
        Field("client_secret", "Client secret", secret=True, required=True),
        Field("site_id", "Site ID", required=True, help="The number that identifies your site in Hotjar."),
    )

    @classmethod
    def clean(cls, config):
        site = str(config.get("site_id") or "").strip()
        if site and not site.isdigit():
            raise ConnectorError("Site ID is a number.")
        return {**config, "site_id": site}

    def oauth_spec(self) -> oauth.OAuthSpec:
        return oauth.OAuthSpec(grant="client_credentials", token_url=f"{BASE}/v1/oauth/token", client_auth="post")

    def setup_help(self):
        return ["In Hotjar, open the integrations or API settings and create an API key. It is a client ID and secret.",
                "API access depends on your Hotjar plan.",
                "Enter the key and your site ID, save, then choose Connect."]

    def _site(self) -> str:
        site = str(self.config.get("site_id") or "")
        if not site.isdigit():
            raise ConnectorError("Enter the Hotjar site ID and save.")
        return f"{BASE}/v1/sites/{site}"

    def _pages(self, url: str, max_pages: int):
        cursor = None
        for _ in range(max_pages):
            params = {"limit": PAGE, **({"cursor": cursor} if cursor else {})}
            data = self.get_json(url, params=params)
            yield from data.get("results") or []
            cursor = data.get("next_cursor")
            if not cursor:
                return

    def probe(self) -> str:
        data = self.get_json(f"{self._site()}/surveys", params={"limit": PAGE})
        return f"Connected. {len(data.get('results') or [])} survey(s) on this site."

    def search_feedback(self, keywords: list[str], limit: int) -> dict:
        words = [k.lower().strip() for k in keywords if k.strip()][:8]
        if not words:
            raise ConnectorError("Give at least one keyword.")
        scanned, matched, results = 0, 0, []
        surveys = list(self._pages(f"{self._site()}/surveys", 2))[:MAX_SURVEYS]
        for s in surveys:
            sid = str(s.get("id") or "")
            if not sid.isalnum():
                continue
            questions = {str(q.get("id")): str(q.get("text") or q.get("question") or "")
                         for q in s.get("questions") or [] if isinstance(q, dict)}
            for resp in self._pages(f"{self._site()}/surveys/{sid}/responses", MAX_PAGES):
                scanned += 1
                texts = [(str(a.get("question_id")), " ".join(str(a.get(k) or "") for k in ("answer", "comment")).strip())
                         for a in resp.get("answers") or []]
                hits = [(q, t) for q, t in texts if any(w in t.lower() for w in words)]
                if not hits:
                    continue
                matched += 1
                if len(results) < limit:
                    results.append({"response_id": resp.get("id"), "survey": s.get("name"),
                                    "created_at": str(resp.get("created_time") or "")[:10], "device": resp.get("device"),
                                    "excerpts": [{"question": questions.get(q, ""), "text": t[:400]} for q, t in hits[:3]]})
        return {"results": results, "responses_scanned": scanned, "responses_matched": matched,
                "surveys_scanned": len(surveys)}
