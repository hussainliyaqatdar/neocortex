"""GitHub repository, read only. NeoCortex reads the code that fires product events to work out what they mean.

Only GET requests are made, the code is read in memory and never written to disk or run, and only the few lines
around each tracking call are kept (see codescan.py)."""
from __future__ import annotations

import re
import time

import httpx

from .base import Connector, ConnectorError, Field

API = "https://api.github.com"
MAX_ARCHIVE_BYTES = 80 * 1024 * 1024
_REPO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$")
_BRANCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,200}$")


class GitHubRepo(Connector):
    kind = "github"
    label = "GitHub repository (read-only)"
    category = "code"
    backing = "rest"
    description = "Reads the code that fires your product events, so NeoCortex can explain what each event means."
    fields = (
        Field("repo", "Repository", required=True, help="owner/name, for example acme/web-app"),
        Field("branch", "Branch", help="Leave empty for the default branch."),
        Field("token", "Access token", secret=True,
              help="A fine-grained personal access token for this repository only, with Contents: Read-only. "
                   "Not needed for a public repository."),
    )

    transport: httpx.BaseTransport | None = None        # tests replace GitHub with a fake here

    @classmethod
    def clean(cls, config: dict) -> dict:
        repo = str(config.get("repo") or "").strip().removeprefix("https://github.com/").removesuffix("/").removesuffix(".git")
        branch = str(config.get("branch") or "").strip()
        if repo and (not _REPO.match(repo) or repo.split("/")[1] in (".", "..")):
            raise ConnectorError("Enter the repository as owner/name.")
        if branch and (not _BRANCH.match(branch) or ".." in branch):
            raise ConnectorError("That branch name is not allowed.")
        return {**config, "repo": repo, "branch": branch}

    def _client(self) -> httpx.Client:
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "NeoCortex"}
        if self.secrets.get("token"):
            headers["Authorization"] = f"Bearer {self.secrets['token']}"
        # httpx drops the Authorization header when a redirect leaves api.github.com
        return httpx.Client(headers=headers, timeout=60, follow_redirects=True, transport=self.transport)

    def _get_repo(self, client: httpx.Client) -> httpx.Response:
        repo = self.clean(self.config)["repo"]
        r = client.get(f"{API}/repos/{repo}")
        if r.status_code in (401, 403):
            raise ConnectorError("GitHub refused the token. Check that it is valid and can read this repository.")
        if r.status_code == 404:
            raise ConnectorError("Repository not found. A private repository needs a token that can read it.")
        if r.status_code != 200:
            raise ConnectorError(f"GitHub answered {r.status_code}.")
        # Classic tokens list their scopes. "repo" can push, so it is refused. Fine-grained tokens list none.
        scopes = {s.strip() for s in r.headers.get("x-oauth-scopes", "").split(",") if s.strip()}
        writable = sorted(s for s in scopes if s in ("repo", "public_repo", "workflow", "delete_repo") or s.startswith(("write:", "admin:")))
        if writable:
            raise ConnectorError(f"This token can write (scopes: {', '.join(writable)}). "
                                 "Use a fine-grained token with Contents: Read-only.")
        return r

    def test(self) -> dict:
        t = time.monotonic()
        try:
            with self._client() as client:
                info = self._get_repo(client).json()
        except (ConnectorError, httpx.HTTPError) as e:
            detail = str(e) if isinstance(e, ConnectorError) else "Could not reach GitHub."
            return {"ok": False, "ms": int((time.monotonic() - t) * 1000), "warnings": [], "detail": detail}
        warnings = [] if self.secrets.get("token") else ["No token: only a public repository can be read."]
        return {"ok": True, "ms": int((time.monotonic() - t) * 1000), "warnings": warnings,
                "detail": f"Can read {info.get('full_name')} ({'private' if info.get('private') else 'public'})."}

    def archive(self) -> bytes:
        """The repository as a gzipped tarball, held in memory."""
        cfg = self.clean(self.config)
        try:
            with self._client() as client:
                info = self._get_repo(client).json()
                ref = cfg["branch"] or info.get("default_branch") or "main"
                with client.stream("GET", f"{API}/repos/{cfg['repo']}/tarball/{ref}") as r:
                    if r.status_code != 200:
                        raise ConnectorError(f"Could not download the code (GitHub answered {r.status_code}).")
                    data = bytearray()
                    for chunk in r.iter_bytes():
                        data += chunk
                        if len(data) > MAX_ARCHIVE_BYTES:
                            raise ConnectorError("The repository is larger than 80 MB. Connect a smaller one.")
                    return bytes(data)
        except httpx.HTTPError as e:
            raise ConnectorError("Could not reach GitHub.") from e
