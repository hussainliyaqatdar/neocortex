"""Granola connector (calls, REST backing). Fixture mode when no API key is set.

Granola's API keys come in two kinds. Personal keys see the creator's own and shared notes. Workspace keys
can be scoped to chosen spaces, so the key itself is the source-side access boundary. Never create a key
with the delete permission. The live path follows the published API docs and is untested against a real account."""
from __future__ import annotations

import time

from .. import granola as g
from .base import Connector, Field


class Granola(Connector):
    kind = "granola"
    label = "Granola"
    category = "calls"
    backing = "rest"
    description = "Sales and customer-success call notes and transcripts. Notes are redacted before the model."
    capabilities = {"rbac_introspection": False, "impersonation": False, "field_masking": False,
                    "incremental_sync": False}
    fields = (
        Field("base_url", "API base URL", default="https://public-api.granola.ai/v1"),
        Field("api_key", "API key", secret=True, help="Leave empty to use built-in fixture notes."),
    )

    def _key(self) -> str:
        return self.secrets.get("api_key", "")

    def test(self) -> dict:
        t = time.monotonic()
        r = g.contract_check(api_key=self._key(), base_url=self.config.get("base_url") or "")
        warnings = []
        if r["mode"] == "fixture":
            warnings.append("Fixture mode: no API key set. Add a key to test the live API.")
        elif not r.get("transcript_present"):
            warnings.append("No transcript in the sample note. The workspace may have transcript access switched off, so reports will use summaries.")
        detail = (f"{r['mode'].capitalize()} mode. {r.get('notes', 0)} note(s) sampled." if r["ok"]
                  else f"Failed: {r.get('detail') or r.get('missing_fields')}")
        return {"ok": bool(r["ok"]), "detail": detail, "ms": int((time.monotonic() - t) * 1000), "warnings": warnings}

    def search_notes(self, keywords, limit):
        return g.search_notes(keywords, limit, api_key=self._key(), base_url=self.config.get("base_url") or "")
