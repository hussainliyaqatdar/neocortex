"""Base class for connectors that sign in with OAuth. Adds the token to requests and retries sensibly."""
from __future__ import annotations

import time

import httpx

from .. import oauth
from .base import Connector, ConnectorError

MAX_BYTES = 4_000_000


class OAuthConnector(Connector):
    auth = "oauth_code"

    def oauth_spec(self) -> oauth.OAuthSpec:
        raise NotImplementedError

    def status(self) -> dict:
        return oauth.status(self)

    def request(self, method: str, url: str, *, headers: dict | None = None, **kw) -> httpx.Response:
        """One authenticated call. A 401 refreshes the token once; a 429 waits briefly and tries once more."""
        refreshed = waited = False
        force = False
        while True:
            token = oauth.access_token(self, force=force)
            h = {"Accept": "application/json", **(headers or {}), "Authorization": f"Bearer {token}"}
            try:
                with oauth.http() as c:
                    r = c.request(method, url, headers=h, **kw)
            except httpx.HTTPError as e:
                raise ConnectorError(f"Could not reach {self.label}.") from e
            if r.status_code == 401 and not refreshed:
                refreshed = force = True
                continue
            if r.status_code == 429 and not waited:
                waited, force = True, False
                try:
                    pause = float(r.headers.get("retry-after", "1"))
                except ValueError:
                    pause = 1.0
                time.sleep(min(max(pause, 0.0), 5.0))
                continue
            if len(r.content) > MAX_BYTES:
                raise ConnectorError(f"{self.label} returned too much data. Narrow the request.")
            return r

    def get_json(self, url: str, **kw) -> dict:
        r = self.request("GET", url, **kw)
        return self.check(r)

    def check(self, r: httpx.Response) -> dict:
        if r.status_code in (401, 403):
            raise ConnectorError(f"{self.label} refused access (HTTP {r.status_code}). Check this account's "
                                 "permissions and plan, or reconnect.")
        if r.status_code == 429:
            raise ConnectorError(f"{self.label} is rate limiting. Try again shortly.")
        if r.status_code >= 300:
            raise ConnectorError(f"{self.label} returned HTTP {r.status_code}.")
        try:
            return r.json()
        except ValueError as e:
            raise ConnectorError(f"{self.label} sent a reply that was not JSON.") from e

    def test(self) -> dict:
        t = time.monotonic()
        try:
            detail = self.probe()
            ok = True
        except ConnectorError as e:
            detail, ok = str(e), False
        return {"ok": ok, "detail": detail, "warnings": [], "ms": int((time.monotonic() - t) * 1000)}

    def probe(self) -> str:
        """A cheap read that proves the connection works. Returns a sentence for the admin."""
        raise NotImplementedError
