"""Granola connector (calls). Read-only.

Two modes behind one interface:
  fixture: Granola-shaped notes generated with the demo data (default, no account needed).
  live:    Granola public REST API, `Authorization: Bearer <key>` against
           https://public-api.granola.ai/v1 (needs a Business or Enterprise plan key).

The live path follows Granola's published API docs but has NOT been run against a real account yet.
Verifying it is a Phase 0 spike task (see the Spike checks page).
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone

import httpx

from . import seed
from .config import settings
from .redact import redactor


class GranolaError(RuntimeError):
    pass


def _load_fixture() -> list[dict]:
    p = seed.DATA_DIR / "granola_fixture.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else []


def known_names_from_fixture() -> set[str]:
    names: set[str] = set()
    for n in _load_fixture():
        for a in n.get("attendees", []):
            if a.get("name"):
                names.add(a["name"])
        if n.get("owner", {}).get("name"):
            names.add(n["owner"]["name"])
    return names


def _normalise(note: dict, keywords: list[str], max_excerpts: int = 3) -> dict | None:
    kws = [k.lower() for k in keywords if k.strip()]
    transcript = note.get("transcript") or []
    summary = note.get("summary_text") or ""
    haystack_summary = summary.lower()
    hits, excerpts = 0, []
    for t in transcript:
        txt = (t.get("text") or "")
        low = txt.lower()
        m = sum(1 for k in kws if k in low)
        if m:
            hits += m
            sp = t.get("speaker", {})
            excerpts.append({"speaker": sp.get("attribution") or sp.get("source") or "unknown",
                             "text": redactor.text(txt), "t": t.get("start_time")})
    hits += sum(2 for k in kws if k in haystack_summary)
    if not hits:
        return None
    return {
        "note_id": note["id"],
        "title": redactor.text(note.get("title") or ""),
        "created_at": note.get("created_at"),
        "summary": redactor.text(summary),
        "matches": hits,
        "excerpts": excerpts[:max_excerpts],
        "has_transcript": bool(transcript),
    }


def _live_fetch(limit_notes: int = 10, api_key: str = "", base_url: str = "") -> list[dict]:
    headers = {"Authorization": f"Bearer {api_key or settings.granola_api_key}"}
    after = (datetime.now(timezone.utc) - timedelta(days=120)).strftime("%Y-%m-%d")
    out: list[dict] = []
    with httpx.Client(base_url=base_url or settings.granola_base_url, headers=headers, timeout=20) as c:
        r = c.get("/notes", params={"created_after": after, "page_size": 30})
        if r.status_code in (401, 403):
            raise GranolaError(f"Granola rejected the key (HTTP {r.status_code}).")
        r.raise_for_status()
        for item in (r.json().get("notes") or [])[:limit_notes]:
            time.sleep(0.25)  # stay well under 5 requests per second
            g = c.get(f"/notes/{item['id']}", params={"include": "transcript"})
            if g.status_code == 429:
                time.sleep(1.5)
                g = c.get(f"/notes/{item['id']}", params={"include": "transcript"})
            if g.status_code == 200:
                out.append(g.json())
    return out


def search_notes(keywords: list[str], limit: int = 5, api_key: str | None = None, base_url: str = "") -> dict:
    """api_key=None uses the environment setting. api_key="" forces fixture mode."""
    key = settings.granola_api_key if api_key is None else api_key
    mode = "live" if key else "fixture"
    notes = _live_fetch(api_key=key, base_url=base_url) if mode == "live" else _load_fixture()
    results = [r for r in (_normalise(n, keywords) for n in notes) if r]
    results.sort(key=lambda r: r["matches"], reverse=True)
    return {
        "mode": mode,
        "notes_scanned": len(notes),
        "notes_matched": len(results),
        "results": results[: max(1, min(limit, 8))],
    }


def contract_check(api_key: str | None = None, base_url: str = "") -> dict:
    """Can we reach the source and parse the fields we depend on?"""
    key = settings.granola_api_key if api_key is None else api_key
    mode = "live" if key else "fixture"
    try:
        notes = _live_fetch(limit_notes=1, api_key=key, base_url=base_url) if mode == "live" else _load_fixture()
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "detail": str(e)[:200], "mode": mode}
    needed = {"id", "title", "created_at", "summary_text"}
    missing = [f for f in needed if notes and f not in notes[0]]
    has_t = bool(notes and notes[0].get("transcript"))
    return {"ok": bool(notes) and not missing, "mode": mode, "notes": len(notes),
            "missing_fields": missing, "transcript_present": has_t}
