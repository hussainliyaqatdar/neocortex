"""NeoCortex's side of the ontology engine, NVIDIA Auto Ontology, run privately by engine/setup.py.

The engine reads the warehouse and builds the ontology. It hands it over as Apache Ossie documents, which
NeoCortex imports into its own data model. Sign-in, organizations, access rules, SQL and audit stay here:
the engine never answers a user's question, and its address is never exposed to a browser."""
from __future__ import annotations

import io
import logging
import time
import zipfile

import httpx
import yaml

from .config import settings

log = logging.getLogger("neocortex.engine")

_HEADERS = {"x-auto-ontology-user-id": "neocortex"}      # the engine trusts this header, so it stays private
_POLL_S = 10


class EngineError(RuntimeError):
    pass


def serves(rec: dict | None) -> bool:
    """Is this warehouse one the engine builds the ontology for? The trial covers the sample warehouse only."""
    return bool(settings.engine_url and rec and rec["kind"] == "wwi_sample")


def _call(method: str, path: str, **kw) -> httpx.Response:
    try:
        res = httpx.request(method, f"{settings.engine_url}/api{path}", headers=_HEADERS, timeout=120, **kw)
    except httpx.HTTPError as e:
        raise EngineError("The ontology engine is not reachable. Start it with: python engine/setup.py") from e
    if res.status_code >= 400:
        log.warning("Engine %s %s returned %s: %s", method, path, res.status_code, res.text[:500])
        raise EngineError(f"The ontology engine returned an error ({res.status_code}).")
    return res


def status() -> dict:
    return _call("GET", "/semantic-compilation/status").json()


def compile_ontology(progress, timeout_s: int = 7200) -> None:
    """Build the ontology if the engine has none, and wait until it is ready."""
    state = status()
    if state.get("calculated") and not state.get("running"):
        return
    if not state.get("running"):
        _call("POST", "/semantic-compilation/trigger")
    failed_before = state.get("last_failure_at")
    started = time.monotonic()
    while time.monotonic() - started < timeout_s:
        time.sleep(_POLL_S)
        state = status()
        if state.get("calculated") and not state.get("running"):
            return
        if state.get("last_failure_at") not in (None, failed_before) and not state.get("running"):
            raise EngineError("The ontology engine could not build the ontology. Its log has the details.")
        progress(f"The ontology engine is working ({int((time.monotonic() - started) / 60)} min)")
    raise EngineError("The ontology engine is taking too long. It keeps working: run this again later.")


def export_ossie() -> dict[str, dict]:
    """The engine's ontology as parsed Apache Ossie documents, by file name."""
    body = _call("POST", "/model/export", json={"format": "ossie", "include_ontology": True}).content
    try:
        with zipfile.ZipFile(io.BytesIO(body)) as z:
            return {name: yaml.safe_load(z.read(name)) for name in z.namelist()}
    except (zipfile.BadZipFile, yaml.YAMLError) as e:
        raise EngineError("The ontology engine sent an export NeoCortex could not read.") from e
