"""The ACME insurance demo warehouse: a SQLite file built from the data.world benchmark CSVs.

Source: https://github.com/datadotworld/cwd-benchmark-data (Apache 2.0, licence in demo_data/acme/LICENSE.txt).
The benchmark has no product events, so `app_events` is synthetic and generated here with a fixed seed. Its
events match the tracking calls in the sample app under demo_data/acme_app, except on purpose:
`legacy_sync_completed` has no code, and the sample app tracks `chat_opened` which never fired.

No keys or foreign keys are declared, like many real warehouses, so relationships have to be inferred."""
from __future__ import annotations

import csv
import json
import random
import re
import sqlite3
import threading
from datetime import datetime, timedelta
from pathlib import Path

from .config import ROOT

SOURCE = Path(__file__).resolve().parent / "demo_data" / "acme"
DB_PATH = ROOT / "data" / "acme_demo.db"
_lock = threading.Lock()


def _value(raw: str):
    v = raw.strip()
    if v == "" or v.upper() == "NULL":
        return None
    if re.fullmatch(r"-?(0|[1-9]\d{0,14})", v):
        return int(v)
    if re.fullmatch(r"-?\d+\.\d+", v):
        return float(v)
    return v


def _column_type(values: list) -> str:
    seen = [v for v in values if v is not None]
    if seen and all(isinstance(v, int) for v in seen):
        return "INTEGER"
    if seen and all(isinstance(v, (int, float)) for v in seen):
        return "REAL"
    if seen and all(isinstance(v, str) and re.match(r"\d{4}-\d{2}-\d{2}", v) for v in seen):
        return "DATE"
    return "TEXT"


def read_csv(path: Path) -> tuple[list[str], list[list]]:
    """Lower-case column names. A repeated header (Agreement.csv has one) gets a numbered name."""
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = [r for r in csv.reader(f) if any(c.strip() for c in r)]
    header, seen = [], {}
    for h in rows[0]:
        name = re.sub(r"[^a-z0-9_]+", "_", h.strip().lower()).strip("_") or "column"
        seen[name] = seen.get(name, 0) + 1
        header.append(name if seen[name] == 1 else f"{name}_{seen[name]}")
    body = [[_value(r[i]) if i < len(r) else None for i in range(len(header))] for r in rows[1:]]
    return header, body


def events(party_ids: list[int], claims: list[dict]) -> list[tuple]:
    """Synthetic product events. Deterministic, so demos and tests see the same rows."""
    rnd = random.Random(7)
    out: list[tuple] = []
    start = datetime(2019, 1, 1, 8, 0, 0)

    def add(name, when, party, claim=None, page="", platform="web", **props):
        out.append((len(out) + 1, name, when.strftime("%Y-%m-%d %H:%M:%S"), f"u{party:04d}", party, claim, page,
                    platform, json.dumps(props) if props else None))

    for i in range(400):
        party = rnd.choice(party_ids)
        t = start + timedelta(days=rnd.randrange(360), minutes=rnd.randrange(720))
        platform = rnd.choice(["web", "web", "ios", "android"])
        add("quote_started", t, party, page="/quote", platform=platform, product=rnd.choice(["home", "auto"]))
        if rnd.random() < 0.62:
            add("quote_completed", t + timedelta(minutes=6), party, page="/quote/result", platform=platform,
                premium_estimate=rnd.randrange(600, 2400, 50))
            if rnd.random() < 0.45:
                add("policy_purchased", t + timedelta(minutes=12), party, page="/checkout", platform=platform,
                    payment_method=rnd.choice(["card", "bank"]))
            elif rnd.random() < 0.3:
                add("payment_failed", t + timedelta(minutes=11), party, page="/checkout", platform=platform,
                    error_code=rnd.choice(["declined", "timeout"]))
    for claim in claims:
        for n in range(40):
            party = rnd.choice(party_ids)
            t = start + timedelta(days=rnd.randrange(30, 340), minutes=rnd.randrange(720))
            cid = claim["claim_identifier"]
            add("claim_form_started", t, party, cid, "/claims/new", rnd.choice(["web", "ios"]))
            if rnd.random() < 0.25:
                add("document_upload_failed", t + timedelta(minutes=3), party, cid, "/claims/new", reason="file_too_large")
            if rnd.random() < 0.7:
                add("claim_submitted", t + timedelta(minutes=8), party, cid, "/claims/new", has_documents=rnd.random() < 0.8)
                add("claim_status_viewed", t + timedelta(days=2), party, cid, "/claims/status")
    for n in range(25):
        add("legacy_sync_completed", start + timedelta(days=n * 14), rnd.choice(party_ids), page="", platform="server")
    return out


def build(path: Path = DB_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".building")
    tmp.unlink(missing_ok=True)
    db = sqlite3.connect(tmp)
    try:
        claims: list[dict] = []
        parties: list[int] = []
        for f in sorted(SOURCE.glob("*.csv")):
            table = f.stem.lower()
            header, body = read_csv(f)
            types = [_column_type([r[i] for r in body]) for i in range(len(header))]
            db.execute(f'CREATE TABLE "{table}" ({", ".join(f"{chr(34)}{h}{chr(34)} {t}" for h, t in zip(header, types))})')
            db.executemany(f'INSERT INTO "{table}" VALUES ({", ".join("?" * len(header))})', body)
            if table == "claim":
                claims = [dict(zip(header, r)) for r in body]
            if table == "party":
                parties = [r[header.index("party_identifier")] for r in body]
        db.execute('CREATE TABLE app_events (event_id INTEGER, event_name TEXT, occurred_at TIMESTAMP, user_id TEXT, '
                   'party_identifier INTEGER, claim_identifier INTEGER, page TEXT, platform TEXT, properties TEXT)')
        db.executemany("INSERT INTO app_events VALUES (?,?,?,?,?,?,?,?,?)", events(parties, claims))
        db.commit()
    finally:
        db.close()
    tmp.replace(path)


def ensure() -> Path:
    with _lock:
        if not DB_PATH.exists():
            build()
    return DB_PATH
