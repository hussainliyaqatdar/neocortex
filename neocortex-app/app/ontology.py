"""Infer the semantic model (ontology) of a connected warehouse.

The data stays in the warehouse. NeoCortex reads it live with aggregate queries and keeps only meaning: entities,
keys, joins, column descriptions, category labels, event meanings and metric formulas. No rows are stored.

Order of work, and why:
1. Declared keys from the database, then keys and joins worked out from names and checked against the values.
   These are plain rules, so the same warehouse gives the same result.
2. Product events from the events table, matched to the code that fires them.
3. A model, only when one is allowed for this warehouse, words the descriptions and proposes more metrics.
   It never decides a key or a join, and a metric is kept only if its query runs.

Everything inferred is a draft. An approved or hand-edited entry is never overwritten."""
from __future__ import annotations

import asyncio
import itertools
import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path

from agents import Agent, AgentOutputSchema, Runner
from pydantic import BaseModel, Field
from sqlalchemy import delete, insert, select, update

from . import appdb, codescan, connectors, engine, knowledge, ossie, prompts, sqlguard, tenancy, tracing
from .config import settings
from .llm import make_model, make_settings, model_name
from .redact import redactor

log = logging.getLogger("neocortex.ontology")

SYSTEM = "NeoCortex"               # updated_by for anything inferred, so a later run may replace it
MAX_TABLES = 200
MAX_CODES = 12
PROFILE_BATCH = 25
MAX_EVENTS = 500
MAX_RULE_METRICS = 24
DEMO_CODE = Path(__file__).resolve().parent / "demo_data" / "acme_app"

_PERSONAL = {"email", "phone", "mobile", "ssn", "dob", "birth", "birthdate", "birthday", "passport", "iban",
             "surname", "firstname", "lastname", "fullname", "nickname", "address", "street", "zip", "postcode",
             "postal", "ip"}
_PEOPLE_TABLES = {"person", "party", "customer", "customers", "user", "users", "contact", "contacts", "employee",
                  "patient", "member", "people"}
_NUMERIC = re.compile(r"INT|DEC|NUMERIC|REAL|FLOAT|DOUBLE|NUMBER|MONEY|FIXED", re.I)
_ID_END = re.compile(r"(^|_)(id|identifier|key|uuid|guid)$")
_AMOUNT_WORDS = {"amount", "price", "cost", "fee", "total", "revenue", "value", "premium", "payment", "balance",
                 "salary", "spend"}


class OntologyError(ValueError):
    pass


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ------------------------------------------------------------------------------ names
def words(name: str) -> list[str]:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name)
    return [w for w in re.split(r"[^A-Za-z0-9]+", spaced.lower()) if w]


def humanize(name: str) -> str:
    out = " ".join("ID" if w in ("id", "identifier") else w for w in words(name))
    return out[:1].upper() + out[1:]


def singular(name: str) -> str:
    n = name.lower()
    if n.endswith("ies"):
        return n[:-3] + "y"
    if n.endswith(("sses", "uses", "xes", "ches", "shes")):
        return n[:-2]
    if n.endswith("s") and not n.endswith(("ss", "us", "is")):
        return n[:-1]
    return n


def plural(phrase: str) -> str:
    if phrase.endswith("y") and phrase[-2:-1] not in "aeiou":
        return phrase[:-1] + "ies"
    return phrase + ("es" if phrase.endswith(("s", "x", "ch", "sh")) else "s")


def semantic_type(table: str, column: str, data_type: str) -> str:
    w = set(words(column))
    dt = data_type.upper()
    if _ID_END.search(column.lower()):
        return "identifier"
    if "TIMESTAMP" in dt or "DATETIME" in dt or w & {"timestamp", "ts"} or column.lower().endswith("_at"):
        return "timestamp"
    if dt.startswith("DATE") or "date" in w:
        return "date"
    if "BOOL" in dt or column.lower().startswith(("is_", "has_")) or "indicator" in w or "flag" in w:
        return "flag"
    if w & {"code", "type", "status", "category", "reason", "channel", "platform", "device", "country", "state"}:
        return "category"
    if _NUMERIC.search(dt):
        if w & {"latitude", "longitude", "altitude", "accuracy", "ratio", "rate", "percent", "pct", "year", "age"}:
            return "measure"
        if w & {"count", "number", "qty", "quantity"}:
            return "count"
        return "amount" if w & _AMOUNT_WORDS else "measure"
    return "text"


def is_personal(table: str, column: str, stype: str) -> bool:
    if stype == "identifier":
        return False
    w = set(words(column))
    return bool(w & _PERSONAL) or ("name" in w and bool(set(words(table)) & _PEOPLE_TABLES))


# ------------------------------------------------------------------------------ reading the warehouse
class Source:
    """One warehouse, read through its connector. Identifiers come from the catalog and are always quoted."""

    def __init__(self, rec: dict):
        self.rec = rec
        self.conn = connectors.instance(rec)
        self.dialect = self.conn.dialect or "postgres"
        cat = connectors.catalog_of(rec, refresh=True)
        scope = connectors.scope_of(rec)
        self.tables: dict[str, dict] = {}
        for item in sorted(scope, key=lambda s: s["table"])[:MAX_TABLES]:
            cols = cat.get(item["schema"], {}).get(item["table"])
            if not cols:
                continue
            allowed = set(item["columns"])
            keep = [c for c in cols if c["name"] in allowed]
            if keep:
                self.tables[item["table"]] = {"schema": item["schema"], "columns": keep}
        if not self.tables:
            raise OntologyError("No tables are shared with NeoCortex for this warehouse. Choose them under "
                                "Data dictionary, then run this again.")

    def ref(self, table: str) -> str:
        return f"{self.conn.quote_name(self.tables[table]['schema'])}.{self.conn.quote_name(table)}"

    def q(self, name: str) -> str:
        return self.conn.quote_name(name)

    def rows(self, sql: str, limit: int = 500) -> list[list] | None:
        """None when the query fails, so one awkward table does not stop the run."""
        try:
            return self.conn.query(sql, limit, max(settings.sql_timeout_s, 60))["rows"]
        except Exception as e:  # noqa: BLE001
            log.warning("Profiling query failed (%s): %s", type(e).__name__, str(e)[:200])
            return None


def profile(src: Source, table: str) -> tuple[int | None, dict[str, dict]]:
    cols = src.tables[table]["columns"]
    total, stats = None, {}

    def count(batch: list[dict], distinct: bool = True) -> bool:
        nonlocal total
        parts = ["COUNT(*)"]
        for c in batch:
            parts.append(f"COUNT({src.q(c['name'])})")
            if distinct:
                parts.append(f"COUNT(DISTINCT {src.q(c['name'])})")
        res = src.rows(f"SELECT {', '.join(parts)} FROM {src.ref(table)}", 1)
        if not res:
            return False
        total = int(res[0][0])
        step = 2 if distinct else 1
        for j, c in enumerate(batch):
            stats[c["name"]] = {"filled": int(res[0][1 + step * j]),
                                "distinct": int(res[0][2 + step * j]) if distinct else None}
        return True

    for i in range(0, len(cols), PROFILE_BATCH):
        batch = cols[i:i + PROFILE_BATCH]
        if not count(batch):
            # one column that cannot be compared (json in PostgreSQL) fails the query, so go one at a time
            for c in batch:
                if not count([c]):
                    count([c], distinct=False)
    return total, stats


def read_tables(src: Source, progress) -> dict[str, dict]:
    out = {}
    for n, (table, t) in enumerate(src.tables.items(), 1):
        progress(f"Reading {table} ({n} of {len(src.tables)})")
        total, stats = profile(src, table)
        columns = []
        for pos, c in enumerate(t["columns"]):
            name, dtype = c["name"], str(c.get("type") or "")
            stype = semantic_type(table, name, dtype)
            pii = is_personal(table, name, stype)
            s = stats.get(name)
            codes = []
            if s and total and not pii and stype in ("category", "flag", "text") \
                    and 0 < (s["distinct"] or 0) <= MAX_CODES and s["distinct"] < s["filled"]:
                res = src.rows(f"SELECT DISTINCT {src.q(name)} FROM {src.ref(table)} WHERE {src.q(name)} IS NOT NULL "
                               f"ORDER BY 1", MAX_CODES)
                values = [str(r[0]) for r in res or []]
                if values and all(len(v) <= 40 and redactor.text(v) == v for v in values):
                    codes = values
            columns.append({"name": name, "position": pos, "data_type": dtype[:60], "semantic_type": stype, "pii": pii,
                            "filled": s["filled"] if s else None, "distinct": s["distinct"] if s else None,
                            "null_pct": round(100 * (total - s["filled"]) / total) if s and total else None,
                            "codes": codes})
        out[table] = {"schema": t["schema"], "row_count": total, "columns": columns}
    return out


# ------------------------------------------------------------------------------ keys and joins
def find_keys(src: Source, tables: dict[str, dict], declared: dict) -> None:
    for table, t in tables.items():
        pk = declared.get((t["schema"], table))
        if pk:
            t["primary_key"], t["key_source"] = pk, "declared"
            continue
        total = t["row_count"]
        t["primary_key"], t["key_source"] = [], "none"
        if not total:
            continue
        full = {c["name"]: c for c in t["columns"] if c["filled"] == total}
        stem = singular(table)
        last = singular(words(table)[-1]) if words(table) else stem
        named = [n for n in (f"{table}_identifier", f"{table}_id", f"{stem}_identifier", f"{stem}_id", "id",
                             f"{table}_key", f"{stem}_key", f"{stem}_code", f"{last}_id" if "event" in last else "")
                 if n in full]
        unique = [n for n, c in full.items() if c["distinct"] == total]
        ids = [n for n, c in full.items() if c["semantic_type"] == "identifier"]
        pick = next((n for n in named if n in unique), None)
        # Several id columns and none named after the table: a link table, where one of them being unique in a
        # small sample proves nothing.
        if not pick and len(ids) == 1 and ids[0] in unique:
            pick = ids[0]
        if pick:
            t["primary_key"], t["key_source"] = [pick], "inferred"
            continue
        parts = sorted((n for n, c in full.items() if c["semantic_type"] in ("identifier", "category", "date")),
                       key=lambda n: (full[n]["semantic_type"] != "identifier", full[n]["position"]))[:6]
        natural = tuple(n for n, c in full.items() if n in ids or n.endswith("_code"))
        sizes = [[natural]] if len(ids) >= 2 else []
        for combos in sizes + [itertools.combinations(parts, size) for size in (2, 3)]:
            for combo in combos:
                if not any(full[n]["semantic_type"] == "identifier" for n in combo):
                    continue
                res = src.rows(f"SELECT COUNT(*) FROM (SELECT DISTINCT {', '.join(map(src.q, combo))} "
                               f"FROM {src.ref(table)}) d", 1)
                if res and int(res[0][0]) == total:
                    t["primary_key"], t["key_source"] = list(combo), "inferred"
                    break
            if t["primary_key"]:
                break


def _candidates(tables: dict[str, dict]) -> list[tuple[str, str, str, str]]:
    """(from table, column, to table, to column) pairs whose names say they join."""
    keys: dict[str, list[str]] = {}
    for table, t in tables.items():
        if len(t["primary_key"]) == 1:
            keys.setdefault(t["primary_key"][0], []).append(table)

    def owner(column: str, holders: list[str]) -> str:
        stem = singular(_ID_END.sub("", re.sub(r"_code$", "", column)) or column)
        return next((h for h in holders if singular(h) == stem), None) \
            or max(holders, key=lambda h: tables[h]["row_count"] or 0)

    out = []
    for table, t in tables.items():
        for c in t["columns"]:
            col = c["name"]
            if not (_ID_END.search(col) or col.endswith("_code")):
                continue
            target = None
            exact = [k for k in keys if k != "id" and (col == k or (col.endswith("_" + k) and _ID_END.search(k)))]
            if exact:
                key = max(exact, key=len)
                to = owner(key, keys[key])
                # the owner of a key does not point anywhere with it, except to itself through a role prefix
                if not (to == table and col == key):
                    target = (to, key)
            if not target:
                stem = _ID_END.sub("", col)
                if stem and stem != col:
                    for other, o in tables.items():
                        if other != table and len(o["primary_key"]) == 1 and (
                                singular(other) == singular(stem) or stem.endswith("_" + singular(other))):
                            if o["primary_key"][0] == "id" or _ID_END.search(o["primary_key"][0]):
                                target = (other, o["primary_key"][0])
                                break
            if target:
                out.append((table, col, target[0], target[1]))
    return out


def _match(src: Source, table: str, column: str, to: str, to_column: str) -> tuple[int | None, int]:
    """(percent of distinct values found in the target, number of distinct values checked)."""
    base = f"(SELECT DISTINCT {src.q(column)} AS v FROM {src.ref(table)} WHERE {src.q(column)} IS NOT NULL) a"
    total = src.rows(f"SELECT COUNT(*) FROM {base}", 1)
    if not total or not int(total[0][0]):
        return None, 0
    hit = src.rows(f"SELECT COUNT(*) FROM {base} WHERE EXISTS (SELECT 1 FROM {src.ref(to)} b "
                   f"WHERE b.{src.q(to_column)} = a.v)", 1)
    if hit is None:
        return None, int(total[0][0])
    return round(100 * int(hit[0][0]) / int(total[0][0])), int(total[0][0])


def find_joins(src: Source, tables: dict[str, dict], declared: list[dict], progress) -> list[dict]:
    progress("Working out how the tables join")
    out, done = [], set()

    def cardinality(table: str, columns: list[str]) -> str:
        return "one to one" if tables[table]["primary_key"] == columns else "many to one"

    for fk in declared:
        table, to = fk["from"][1], fk["to"][1]
        if table not in tables or to not in tables or tables[table]["schema"] != fk["from"][0]:
            continue
        done.add((table, tuple(fk["columns"])))
        out.append({"from_table": table, "from_column": ", ".join(fk["columns"]), "to_table": to,
                    "to_column": ", ".join(fk["to_columns"]), "cardinality": cardinality(table, fk["columns"]),
                    "match_pct": None, "confidence": "High", "evidence": "Declared foreign key in the database."})
    for table, column, to, to_column in _candidates(tables):
        if (table, (column,)) in done:
            continue
        pct, seen = _match(src, table, column, to, to_column)
        if pct is not None and pct < 50:
            continue
        if seen == 0:
            confidence, evidence = "Low", "The names match. The column is empty, so the values could not be checked."
        elif pct is None:
            confidence, evidence = "Low", "The names match. The values could not be compared (different types)."
        else:
            confidence = "Low" if pct < 95 else "High" if seen >= 10 else "Medium"
            evidence = f"The names match, and {pct}% of {seen} distinct values were found in {to}.{to_column}."
            if confidence == "Medium":
                evidence += " There are too few values to be sure."
        out.append({"from_table": table, "from_column": column, "to_table": to, "to_column": to_column,
                    "cardinality": cardinality(table, [column]), "match_pct": pct, "confidence": confidence,
                    "evidence": evidence})
    return out


def _check_engine_joins(src: Source, joins: list[dict]) -> None:
    """A join the engine proposes is kept only if the data does not contradict it, like NeoCortex's own."""
    for join in [j for j in joins if j.pop("from_engine", False)]:
        if "," in join["from_column"]:
            join["confidence"] = "Low"
            continue
        pct, seen = _match(src, join["from_table"], join["from_column"], join["to_table"], join["to_column"])
        if pct is not None and pct < 50:
            joins.remove(join)
        elif pct is None:
            join["confidence"] = "Low"
            join["evidence"] += " The values could not be checked."
        else:
            join["match_pct"] = pct
            join["confidence"] = "Low" if pct < 95 else "High" if seen >= 10 else "Medium"
            join["evidence"] += f" {pct}% of {seen} distinct values were found in {join['to_table']}."


# ------------------------------------------------------------------------------ plain-rules wording
def _events_columns(table: str, t: dict) -> dict | None:
    by = {c["name"]: c for c in t["columns"]}
    name = next((n for n in ("event_name", "event", "event_type", "event_key") if n in by), None)
    if not name and "event" in table and "name" in by:
        name = "name"
    times = [c["name"] for c in t["columns"] if c["semantic_type"] in ("timestamp", "date")]
    if not name or not times:
        return None
    ts = next((n for n in ("occurred_at", "ts", "timestamp", "event_time", "time", "created_at") if n in by), times[0])
    user = next((n for n in ("user_id", "distinct_id", "customer_id", "anonymous_id", "party_identifier",
                             "session_id") if n in by), None)
    return {"name": name, "ts": ts, "user": user}


def describe(tables: dict[str, dict], joins: list[dict]) -> None:
    out_of: dict[str, list[dict]] = {}
    for j in joins:
        out_of.setdefault(j["from_table"], []).append(j)
    for table, t in tables.items():
        events = _events_columns(table, t)
        entity = humanize(singular(table))
        targets = out_of.get(table, [])
        subtype = next((j for j in targets if j["cardinality"] == "one to one"), None)
        if events:
            t["kind"], t["events"] = "events", events
        elif subtype:
            t["kind"] = "subtype"
        elif len(t["primary_key"]) > 1 and len(targets) >= 1:
            t["kind"] = "link"
        else:
            t["kind"] = "entity"
        t["entity"] = entity
        if t["kind"] == "events":
            t["grain"] = "One row per event that was fired."
            t["description"] = "Product events: what users and systems did, and when."
        elif t["kind"] == "subtype":
            parent = humanize(singular(subtype["to_table"])).lower()
            t["grain"] = f"One row per {parent} that is also a {entity.lower()}."
            t["description"] = f"The {parent} records that are of the kind {entity.lower()}."
        elif len(t["primary_key"]) > 1:
            t["grain"] = "One row per combination of " + ", ".join(humanize(c).lower() for c in t["primary_key"]) + "."
            linked = sorted({humanize(singular(j["to_table"])).lower() for j in targets})
            t["description"] = f"Links {', '.join(linked)}." if linked else f"Records of {entity.lower()}."
        else:
            t["grain"] = f"One row per {entity.lower()}." if t["primary_key"] else "No unique key was found."
            t["description"] = f"Records of {plural(entity.lower())}."
        refs = {c: j for j in targets for c in j["from_column"].split(", ")}
        for c in t["columns"]:
            label = humanize(c["name"])
            c["business_name"] = label
            if c["name"] in refs:
                text = f"Points to the {humanize(singular(refs[c['name']]['to_table'])).lower()} this row belongs to."
            elif c["name"] in t["primary_key"]:
                text = f"Part of the key that identifies one {entity.lower()}." if len(t["primary_key"]) > 1 \
                    else f"Unique identifier of the {entity.lower()}."
            elif c["semantic_type"] in ("date", "timestamp"):
                text = f"{label} of the {entity.lower()}."
            elif c["codes"]:
                text = f"{label}. Values: {', '.join(c['codes'])}."
            else:
                text = f"{label} of the {entity.lower()}."
            if c["null_pct"] == 100:
                text += " Currently empty."
            c["description"] = text


# ------------------------------------------------------------------------------ metrics
def _days_between(dialect: str, start: str, end: str) -> str:
    if dialect == "sqlite":
        return f"AVG(julianday({end}) - julianday({start}))"
    if dialect == "snowflake":
        return f"AVG(DATEDIFF('day', {start}, {end}))"
    return f"AVG(CAST({end} AS DATE) - CAST({start} AS DATE))"


def rule_metrics(dialect: str, tables: dict[str, dict], joins: list[dict]) -> list[dict]:
    """Obvious metrics that follow from the shape of the data: counts, totals, durations."""
    out: list[dict] = []
    for table, t in tables.items():
        if not t["row_count"]:
            continue
        entity = t["entity"].lower()
        amounts = [c["name"] for c in t["columns"] if c["semantic_type"] == "amount"]
        if t["kind"] == "events":
            user = t["events"]["user"]
            if user:
                out.append({"name": "Active users", "definition": "Distinct users with at least one product event.",
                            "sql": f"SELECT COUNT(DISTINCT {user}) FROM {table}", "rank": 0})
            continue
        kinds = [c["name"] for c in t["columns"] if c["semantic_type"] == "category" and "type" in words(c["name"])
                 and c["null_pct"] != 100]
        for col in amounts:
            mixed = f" It adds up every {humanize(kinds[0]).lower()} together." if kinds else ""
            out.append({"name": f"Total {humanize(col).lower()}", "definition": f"Sum of {humanize(col).lower()} "
                        f"over all {plural(entity)}.{mixed}", "sql": f"SELECT SUM({col}) FROM {table}", "rank": 1})
        names = {c["name"] for c in t["columns"] if c["semantic_type"] in ("date", "timestamp")}
        for start in sorted(n for n in names if "open" in n):
            end = start.replace("open", "close")
            if end in names:
                one = f"{'an' if entity[0] in 'aeiou' else 'a'} {entity}"
                out.append({"name": f"Average days to close {one}",
                            "definition": f"Days from opening to closing {one}, over closed ones.",
                            "sql": f"SELECT {_days_between(dialect, start, end)} FROM {table} "
                                   f"WHERE {end} IS NOT NULL", "rank": 0})
        if t["kind"] == "subtype":
            for j in joins:
                if j["from_table"] != table or j["cardinality"] != "one to one" or ", " in j["from_column"]:
                    continue
                for col in (c["name"] for c in tables[j["to_table"]]["columns"] if c["semantic_type"] == "amount"):
                    out.append({"name": f"Total {entity} amount",
                                "definition": f"Sum of {humanize(col).lower()} for {plural(entity)} only.",
                                "sql": f"SELECT SUM(p.{col}) FROM {table} s JOIN {j['to_table']} p "
                                       f"ON p.{j['to_column']} = s.{j['from_column']}", "rank": 0})
    incoming = {t: sum(j["to_table"] == t for j in joins) for t in tables}
    main = sorted((n for n, t in tables.items() if t["kind"] == "entity" and t["primary_key"] and t["row_count"]
                   and incoming[n]),
                  key=lambda n: (not any(c["semantic_type"] in ("date", "timestamp") and c["null_pct"] != 100
                                         for c in tables[n]["columns"]), -incoming[n], n))[:8]
    for table in main:
        many = plural(tables[table]["entity"].lower())
        out.append({"name": f"Number of {many}", "definition": f"How many {many} there are.",
                    "sql": f"SELECT COUNT(*) FROM {table}", "rank": 2})
    seen, unique = set(), []
    for m in sorted(out, key=lambda m: m["rank"]):
        if m["name"].lower() not in seen:
            seen.add(m["name"].lower())
            unique.append(m)
    return unique[:MAX_RULE_METRICS]


def run_metric(rec: dict, sql: str, tables: dict[str, set[str]], pii: dict[str, set[str]]) -> tuple[bool, object]:
    """Check a formula and run it live. It must give one row with one number (or nothing yet)."""
    conn = connectors.instance(rec)
    try:
        guard = sqlguard.validate(sql, conn.dialect or "postgres", set(tables), denied_columns=pii,
                                  all_columns=tables, max_rows=5, qualify=conn.table_schemas())
        res = conn.query(guard.sql, 5, max(settings.sql_timeout_s, 30))
    except Exception as e:  # noqa: BLE001
        return False, str(e).splitlines()[0][:200] if str(e) else type(e).__name__
    if len(res["rows"]) != 1 or len(res["rows"][0]) != 1:
        return False, "The query must return one row with one number."
    value = res["rows"][0][0]
    if value is not None and not isinstance(value, (int, float)):
        return False, "The query must return a number."
    return True, value


# ------------------------------------------------------------------------------ events
def warehouse_events(src: Source, tables: dict[str, dict]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for table, t in tables.items():
        if t["kind"] != "events":
            continue
        ev = t["events"]
        name, ts = src.q(ev["name"]), src.q(ev["ts"])
        skip = {ev["name"], ev["ts"], "properties", *t["primary_key"]}
        others = [c["name"] for c in t["columns"] if c["name"] not in skip][:30]
        counts = "".join(f", COUNT({src.q(c)})" for c in others)
        res = src.rows(f"SELECT {name}, COUNT(*), MIN({ts}), MAX({ts}){counts} FROM {src.ref(table)} "
                       f"WHERE {name} IS NOT NULL GROUP BY {name} ORDER BY 2 DESC", MAX_EVENTS)
        for r in res or []:
            key = redactor.text(str(r[0]))[:160]
            if key in out:
                continue
            out[key] = {"source_table": table, "count": int(r[1]), "first_seen": str(r[2] or "")[:40],
                        "last_seen": str(r[3] or "")[:40],
                        "properties": [c for c, n in zip(others, r[4:]) if int(n)]}
    return out


def code_sources(rec: dict) -> list[dict]:
    """Where event code is read from: connected GitHub repositories, or the bundled sample for the ACME demo."""
    out = []
    for r in connectors.list_all():
        cls = connectors.REGISTRY.get(r["kind"])
        if cls and cls.category == "code" and r["enabled"]:
            cfg = appdb.jloads(r["config_json"])
            out.append({"id": r["id"], "name": cfg.get("repo") or r["name"], "rec": r, "sample": False})
    if not out and rec["kind"] == "acme_demo":
        out.append({"id": "", "name": "Bundled ACME sample code (demo)", "rec": None, "sample": True})
    return out


def read_code(rec: dict, known: set[str], progress) -> tuple[dict[str, list[dict]], list[str]]:
    found: dict[str, list[dict]] = {}
    notes: list[str] = []
    for source in code_sources(rec):
        progress(f"Reading the code in {source['name']}")
        try:
            if source["sample"]:
                files = codescan.files_from_folder(DEMO_CODE)
            else:
                files = codescan.files_from_archive(connectors.instance(source["rec"]).archive())
        except (connectors.ConnectorError, ValueError) as e:
            notes.append(f"{source['name']}: {e}")
            continue
        for name, refs in codescan.find_events(files, known).items():
            key = redactor.text(name)[:160]
            found.setdefault(key, []).extend({**r.public(), "repo": source["name"], "repo_id": source["id"]} for r in refs)
    return found, notes


def event_wording(name: str, refs: list[dict]) -> tuple[str, str]:
    """(meaning, trigger) from the code alone, for when no model is used."""
    if not refs:
        return f"{humanize(name)}. No code that fires it was found.", ""
    r = refs[0]
    where = r["component"] or r["file"].rsplit("/", 1)[-1]
    how = {"click": "on a click", "form submit": "when a form is submitted", "page or screen view": "when the page or screen is shown",
           "error": "when an error happens", "code path": "from code"}[r["trigger"]]
    return f"{humanize(name)}. Fired {how} in {where}.", r["trigger"]


# ------------------------------------------------------------------------------ model wording (optional)
class ColumnMeaning(BaseModel):
    name: str
    business_name: str = ""
    description: str = ""


class TableMeaning(BaseModel):
    table: str
    entity: str = ""
    grain: str = ""
    description: str = ""
    columns: list[ColumnMeaning] = Field(default_factory=list)


class TableMeanings(BaseModel):
    tables: list[TableMeaning] = Field(default_factory=list)


class MetricIdea(BaseModel):
    name: str
    definition: str
    sql: str


class MetricIdeas(BaseModel):
    metrics: list[MetricIdea] = Field(default_factory=list)


class EventMeaning(BaseModel):
    name: str
    meaning: str = ""
    trigger: str = ""


class EventMeanings(BaseModel):
    events: list[EventMeaning] = Field(default_factory=list)


async def _ask(prompt_key: str, text: str, output_type, user_id: str):
    """One structured model call. The trace records structure only, never the warehouse or code content."""
    with tracing.run_trace(appdb.new_id(), user_id, f"Semantic model: {prompt_key}", settings.llm_mode,
                           model=model_name(), share_content=False, name=prompt_key.replace("_", "-"), tags=("context",)):
        # Choosing metrics is judgment, so the model reasons first. Naming things does not need it.
        agent = Agent(name="Modeller", model=make_model(),
                      model_settings=make_settings(16_384, think=prompt_key == "infer_metrics"),
                      instructions=prompts.render(prompt_key),
                      output_type=AgentOutputSchema(output_type, strict_json_schema=False))
        res = await Runner.run(agent, f"<input>\n{redactor.text(text)[:60_000]}\n</input>", max_turns=2)
    return res.final_output


def _summary(table: str, t: dict, joins: list[dict]) -> str:
    lines = [f"Table {table} ({t['row_count']} rows). Key: {', '.join(t['primary_key']) or 'none found'}."]
    if t.get("description"):
        lines.append(f"About: {t['description']}")
    for c in t["columns"]:
        bits = [c["data_type"] or "unknown type", c["semantic_type"]]
        if c["null_pct"] is not None:
            bits.append(f"{c['null_pct']}% empty")
        if c["distinct"] is not None:
            bits.append(f"{c['distinct']} distinct")
        if c["codes"]:
            bits.append("values: " + ", ".join(c["codes"]))
        if c["pii"]:
            bits.append("personal data")
        lines.append(f"- {c['name']}: {'; '.join(bits)}")
    lines += [f"Join: {table}.{j['from_column']} -> {j['to_table']}.{j['to_column']} ({j['cardinality']})"
              for j in joins if j["from_table"] == table]
    return "\n".join(lines)


async def word_tables(tables: dict, joins: list, user_id: str, progress) -> None:
    names = list(tables)
    for i in range(0, len(names), 6):
        progress(f"Writing descriptions ({min(i + 6, len(names))} of {len(names)} tables)")
        said = await _ask("infer_table", "\n\n".join(_summary(n, tables[n], joins) for n in names[i:i + 6]),
                          TableMeanings, user_id)
        for m in said.tables:
            t = tables.get(m.table.rsplit(".", 1)[-1].lower())
            if not t:
                continue
            for key, size in (("entity", 120), ("grain", 300), ("description", 500)):
                if getattr(m, key).strip():
                    t[key] = redactor.text(getattr(m, key).strip())[:size]
            by = {c.name.lower(): c for c in m.columns}
            for c in t["columns"]:
                s = by.get(c["name"].lower())
                if s:
                    c["business_name"] = redactor.text(s.business_name.strip())[:160] or c["business_name"]
                    c["description"] = redactor.text(s.description.strip())[:500] or c["description"]


async def word_events(events: dict, user_id: str, progress) -> None:
    names = [n for n, e in events.items() if e["refs"]]
    for i in range(0, len(names), 10):
        progress(f"Explaining events ({min(i + 10, len(names))} of {len(names)})")
        text = "\n\n".join(
            f"Event {n}\n" + "\n".join(f"In {r['file']} line {r['line']}:\n{r['snippet']}" for r in events[n]["refs"][:2])
            for n in names[i:i + 10])
        said = await _ask("infer_event", text, EventMeanings, user_id)
        for m in said.events:
            e = events.get(m.name)
            if e and e["refs"] and m.meaning.strip():
                e["meaning"] = redactor.text(m.meaning.strip())[:600]
                e["fired_on"] = m.trigger.strip()[:40] or e["fired_on"]


async def model_metrics(tables: dict, joins: list, events: dict, user_id: str) -> list[dict]:
    # copies that hold earlier versions of records would only invite double counting
    text = "\n\n".join(_summary(n, t, joins) for n, t in tables.items() if not n.endswith("_archive"))
    if events:
        text += "\n\nEvent names and meanings:\n" + "\n".join(f"- {n}: {e['meaning']}" for n, e in list(events.items())[:100])
    said = await _ask("infer_metrics", text, MetricIdeas, user_id)
    return [{"name": redactor.text(m.name.strip())[:120], "definition": redactor.text(m.definition.strip())[:1000],
             "sql": m.sql.strip().rstrip(";")[:4000]} for m in said.metrics[:12] if m.name.strip() and m.sql.strip()]


# ------------------------------------------------------------------------------ saving
def _scoped(table, cid: str):
    return table.c.connector_id == cid


def _save_model(rec: dict, tables: dict, joins: list, events: dict) -> None:
    cid = rec["id"]
    old_joins = {(r["from_table"], r["from_column"], r["to_table"], r["to_column"]): r
                 for r in appdb.get_all(appdb.onto_relationships, connector_id=cid)}
    old_events = {r["name"]: r for r in appdb.get_all(appdb.onto_events, connector_id=cid)}
    with appdb.engine().begin() as c:
        c.execute(delete(appdb.onto_tables).where(_scoped(appdb.onto_tables, cid)))
        c.execute(delete(appdb.onto_columns).where(_scoped(appdb.onto_columns, cid)))
        c.execute(delete(appdb.onto_relationships).where(_scoped(appdb.onto_relationships, cid)))
        c.execute(delete(appdb.onto_events).where(_scoped(appdb.onto_events, cid)))
        for name, t in tables.items():
            c.execute(insert(appdb.onto_tables).values(
                connector_id=cid, schema_name=t["schema"], table_name=name, entity=t["entity"], kind=t["kind"],
                grain=t["grain"], description=t["description"], primary_key=json.dumps(t["primary_key"]),
                key_source=t["key_source"], row_count=t["row_count"]))
            for col in t["columns"]:
                c.execute(insert(appdb.onto_columns).values(
                    connector_id=cid, schema_name=t["schema"], table_name=name, column_name=col["name"],
                    position=col["position"], data_type=col["data_type"], business_name=col["business_name"],
                    description=col["description"], semantic_type=col["semantic_type"], pii=col["pii"],
                    null_pct=col["null_pct"], distinct_count=col["distinct"], codes_json=json.dumps(col["codes"])))
        for j in joins:
            key = (j["from_table"], j["from_column"], j["to_table"], j["to_column"])
            old = old_joins.get(key)
            decided = old if old and old["status"] != "Draft" else None
            c.execute(insert(appdb.onto_relationships).values(
                id=old["id"] if old else appdb.new_id(), connector_id=cid,
                from_schema=tables[j["from_table"]]["schema"], to_schema=tables[j["to_table"]]["schema"],
                status=decided["status"] if decided else "Draft",
                updated_by=decided["updated_by"] if decided else SYSTEM, **j))
        for name, e in events.items():
            old = old_events.get(name)
            kept = old if old and (old["status"] == "Approved" or old["updated_by"] not in (None, SYSTEM)) else None
            c.execute(insert(appdb.onto_events).values(
                connector_id=cid, name=name, source_table=e["source_table"], count=e["count"],
                first_seen=e["first_seen"], last_seen=e["last_seen"], properties_json=json.dumps(e["properties"]),
                meaning=kept["meaning"] if kept else e["meaning"], fired_on=e["fired_on"],
                refs_json=json.dumps(e["refs"]), state=e["state"], status=kept["status"] if kept else "Draft",
                updated_by=kept["updated_by"] if kept else SYSTEM))


def _save_dictionary(rec: dict, tables: dict) -> int:
    """Fill the data dictionary with drafts. Entries a person wrote or approved stay as they are."""
    existing = knowledge.table_entries(rec["id"])
    written = 0
    for name, t in tables.items():
        old = existing.get((t["schema"], name))
        if old and (old["status"] == "Approved" or old["updated_by"] != SYSTEM):
            continue
        knowledge.save_table(rec["id"], t["schema"], name, description=f"{t['description']} {t['grain']}".strip(),
                             status="Draft", user_email=SYSTEM,
                             columns={c["name"]: {"description": c["description"], "pii": c["pii"]} for c in t["columns"]})
        written += 1
    return written


def _area_for(rec: dict) -> str:
    name = f"From {rec['name']}"[:60]
    area = next((a for a in knowledge.list_areas() if a["name"].lower() == name.lower()), None)
    return (area or knowledge.create_area(name, "Metrics inferred from this warehouse. Review before use.", SYSTEM))["id"]


def _save_metrics(rec: dict, tables: dict, ideas: list[dict]) -> tuple[int, int]:
    """(kept, rejected because the query did not run)."""
    allowed = {n: {c["name"] for c in t["columns"]} for n, t in tables.items()}
    pii = {n: {c["name"] for c in t["columns"] if c["pii"]} for n, t in tables.items()}
    t = appdb.metrics_table
    with appdb.engine().begin() as c:      # replace only untouched drafts from an earlier run on this warehouse
        c.execute(delete(t).where((t.c.org_id == tenancy.require()) & (t.c.connector_id == rec["id"])
                                  & (t.c.status == "Draft") & (t.c.updated_by == SYSTEM)))
    kept = rejected = 0
    area = None
    for idea in ideas:
        ok, why = run_metric(rec, idea["sql"], allowed, pii)
        if not ok:
            log.info("Metric '%s' dropped: %s", idea["name"], why)
            rejected += 1
            continue
        area = area or _area_for(rec)
        m = None
        # metric names are unique across the organization, so a second warehouse says which one it means
        for name in (idea["name"][:80], f"{idea['name'][:75 - len(rec['name'][:30])]} ({rec['name'][:30]})"):
            try:
                m = knowledge.create_metric(area, {"name": name, "definition": idea["definition"]},
                                            user_email=SYSTEM, can_approve=False)
                break
            except knowledge.KnowledgeError as e:
                log.info("Metric '%s' not saved: %s", name, e)
        if not m:
            continue
        with appdb.engine().begin() as c:
            c.execute(update(t).where(t.c.id == m["id"]).values(sql=idea["sql"], connector_id=rec["id"]))
        kept += 1
    return kept, rejected


# ------------------------------------------------------------------------------ a run
_active: set[str] = set()
_tasks: set[asyncio.Task] = set()


def latest_run(cid: str) -> dict | None:
    runs = appdb.get_all(appdb.onto_runs, order=appdb.onto_runs.c.started_at, connector_id=cid)
    if not runs:
        return None
    r = runs[-1]
    status, message = r["status"], r["message"]
    if status == "running" and r["id"] not in _active:          # the server restarted mid-run
        status, message = "failed", "The run stopped before it finished. Run it again."
    return {"id": r["id"], "status": status, "message": message, "summary": appdb.jloads(r["summary_json"]),
            "started_at": r["started_at"].isoformat() if r["started_at"] else None,
            "finished_at": r["finished_at"].isoformat() if r["finished_at"] else None, "by": r["created_by"]}


def _set_run(rid: str, **values) -> None:
    with appdb.engine().begin() as c:
        c.execute(update(appdb.onto_runs).where(appdb.onto_runs.c.id == rid).values(**values))


async def infer(rec: dict, user_id: str, progress) -> dict:
    """The whole inference. Database work runs in a thread so the app stays responsive."""
    notes: list[str] = []

    def shape():
        src = Source(rec)
        declared = src.conn.constraints()
        tables = read_tables(src, progress)
        find_keys(src, tables, declared["primary_keys"])
        joins = find_joins(src, tables, declared["foreign_keys"], progress)
        describe(tables, joins)
        return src, tables, joins

    src, tables, joins = await asyncio.to_thread(shape)

    def events_and_code():
        progress("Reading product events")
        seen = warehouse_events(src, tables)
        found, problems = read_code(rec, set(seen), progress)
        out = {}
        for name in list(seen) + sorted(n for n in found if n not in seen):
            data = seen.get(name) or {"source_table": "", "count": None, "first_seen": "", "last_seen": "", "properties": []}
            refs = found.get(name, [])[:codescan.MAX_REFS]
            props = list(dict.fromkeys([p for r in refs for p in r["properties"]] + data["properties"]))
            meaning, fired_on = event_wording(name, refs)
            out[name] = {**data, "refs": refs, "properties": props, "meaning": meaning, "fired_on": fired_on,
                         "state": "both" if name in seen and refs else "data_only" if name in seen else "code_only"}
        return out, problems

    events, problems = await asyncio.to_thread(events_and_code)
    notes += problems

    used_model = False
    ideas: list[dict] = []
    if engine.serves(rec):          # the engine writes the meanings, joins and metrics; NeoCortex keeps its own facts
        def from_engine():
            engine.compile_ontology(progress)
            progress("Importing the Apache Ossie model")
            imported = ossie.apply(engine.export_ossie(), tables, joins)
            progress("Checking the engine's joins against the data")
            _check_engine_joins(src, joins)
            return imported

        try:
            ideas, note = await asyncio.to_thread(from_engine)
            notes.append(note)
            used_model = True
        except (engine.EngineError, ossie.OssieError) as e:
            raise OntologyError(str(e)) from e
        # The engine learns business metrics from past queries. With few or none, NeoCortex's model proposes more.
        if len(ideas) < 8 and settings.llm_mode == "live" and connectors.cloud_ok(rec):
            try:
                progress("Proposing metrics")
                more = await model_metrics(tables, joins, events, user_id)
                have = {m["name"].lower() for m in ideas}
                ideas += [m for m in more if m["name"].lower() not in have]
                notes.append("The engine had few metrics to offer, so NeoCortex's model proposed more.")
            except Exception as e:  # noqa: BLE001
                log.warning("Metric ideas failed: %s", type(e).__name__)
                notes.append("The model could not be reached, so only rule-based metrics were proposed.")
    elif settings.llm_mode != "live":
        notes.append("No model key is set, so names and descriptions come from rules only.")
    elif not connectors.cloud_ok(rec):
        notes.append("This warehouse is not approved for the cloud model, so descriptions come from rules only.")
    else:
        try:
            await word_tables(tables, joins, user_id, progress)
            blocked = [s for s in code_sources(rec) if s["rec"] and not connectors.cloud_ok(s["rec"])]
            if blocked:
                notes.append("Event meanings come from rules only for repositories not approved for the cloud model: "
                             + ", ".join(s["name"] for s in blocked))
            hidden = {s["id"] for s in blocked}
            sendable = {n: e for n, e in events.items() if not any(r["repo_id"] in hidden for r in e["refs"])}
            await word_events(sendable, user_id, progress)
            progress("Proposing metrics")
            ideas = await model_metrics(tables, joins, sendable, user_id)
            used_model = True
        except Exception as e:  # noqa: BLE001
            log.warning("Model wording failed: %s", type(e).__name__)
            notes.append("The model could not be reached, so some descriptions come from rules only.")

    def save():
        progress("Saving and testing metrics")
        _save_model(rec, tables, joins, events)
        written = _save_dictionary(rec, tables)
        names = {m["name"].lower() for m in ideas}
        rules = [m for m in rule_metrics(src.dialect, tables, joins) if m["name"].lower() not in names]
        kept, rejected = _save_metrics(rec, tables, ideas + rules)
        return {"tables": len(tables), "relationships": len(joins), "events": len(events), "metrics": kept,
                "metrics_rejected": rejected, "dictionary_drafts": written, "used_model": used_model, "notes": notes}

    return await asyncio.to_thread(save)


def start(rec: dict, user: dict) -> str:
    cid = rec["id"]
    current = latest_run(cid)
    if current and current["status"] == "running":
        raise OntologyError("A run is already in progress for this warehouse.")
    cls = connectors.REGISTRY[rec["kind"]]
    if not rec["enabled"]:
        raise OntologyError("This warehouse is turned off.")
    if cls.auth and not connectors.instance(rec).status()["connected"]:
        raise OntologyError("Connect this warehouse first.")
    rid = appdb.new_id()
    with appdb.engine().begin() as c:
        c.execute(insert(appdb.onto_runs).values(id=rid, connector_id=cid, status="running", message="Starting",
                                                 started_at=_now(), created_by=user["email"]))
    _active.add(rid)

    async def job():
        try:
            summary = await infer(rec, user["id"], lambda message: _set_run(rid, message=message[:300]))
            _set_run(rid, status="done", message="Done", summary_json=json.dumps(summary), finished_at=_now())
        except OntologyError as e:
            _set_run(rid, status="failed", message=str(e), finished_at=_now())
        except connectors.ConnectorError as e:
            _set_run(rid, status="failed", message=str(e)[:300], finished_at=_now())
        except Exception:  # noqa: BLE001
            log.exception("Inference failed")
            _set_run(rid, status="failed", message="Inference failed. The server log has the details.", finished_at=_now())
        finally:
            _active.discard(rid)

    task = asyncio.get_running_loop().create_task(job())
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return rid


# ------------------------------------------------------------------------------ reading and reviewing
def view(rec: dict) -> dict:
    cid = rec["id"]
    dictionary = knowledge.table_entries(cid)
    cols: dict[str, list[dict]] = {}
    for c in appdb.get_all(appdb.onto_columns, order=appdb.onto_columns.c.position, connector_id=cid):
        written = dictionary.get((c["schema_name"], c["table_name"]), {}).get("columns", {}).get(c["column_name"], {})
        cols.setdefault(c["table_name"], []).append({
            "name": c["column_name"], "type": c["data_type"], "business_name": c["business_name"],
            "description": written.get("description") or c["description"], "semantic_type": c["semantic_type"],
            "pii": bool(c["pii"]), "null_pct": c["null_pct"], "distinct": c["distinct_count"],
            "codes": appdb.jloads(c["codes_json"]) or []})
    tables = []
    for t in appdb.get_all(appdb.onto_tables, order=appdb.onto_tables.c.table_name, connector_id=cid):
        entry = dictionary.get((t["schema_name"], t["table_name"]))
        tables.append({"schema": t["schema_name"], "table": t["table_name"], "entity": t["entity"], "kind": t["kind"],
                       "grain": t["grain"], "description": (entry or {}).get("description") or t["description"],
                       "status": (entry or {}).get("status") or "Draft", "primary_key": json.loads(t["primary_key"]),
                       "key_source": t["key_source"], "row_count": t["row_count"],
                       "columns": cols.get(t["table_name"], [])})
    joins = [{k: r[k] for k in ("id", "from_table", "from_column", "to_table", "to_column", "cardinality", "match_pct",
                                "evidence", "confidence", "status")}
             for r in appdb.get_all(appdb.onto_relationships, order=appdb.onto_relationships.c.from_table, connector_id=cid)]
    events = [{"name": e["name"], "source_table": e["source_table"], "count": e["count"], "first_seen": e["first_seen"],
               "last_seen": e["last_seen"], "properties": json.loads(e["properties_json"]), "meaning": e["meaning"],
               "fired_on": e["fired_on"], "refs": json.loads(e["refs_json"]), "state": e["state"], "status": e["status"]}
              for e in appdb.get_all(appdb.onto_events, order=appdb.onto_events.c.name, connector_id=cid)]
    events.sort(key=lambda e: -(e["count"] or 0))
    areas = {a["id"]: a["name"] for a in knowledge.list_areas()}
    mt = appdb.metrics_table
    with appdb.engine().connect() as c:
        metrics = [{"id": m.id, "name": m.name, "definition": m.definition, "status": m.status, "sql": m.sql or "",
                    "area": areas.get(m.area_id, ""), "inferred": m.updated_by == SYSTEM}
                   for m in c.execute(select(mt).where((mt.c.org_id == tenancy.require()) & (mt.c.connector_id == cid))
                                      .order_by(mt.c.name))]
    return {"run": latest_run(cid), "tables": tables, "relationships": joins, "events": events, "metrics": metrics,
            "questions": questions(tables, joins, events)}


def questions(tables: list[dict], joins: list[dict], events: list[dict]) -> list[dict]:
    """What NeoCortex could not settle on its own."""
    linked = {(j["from_table"], col) for j in joins if j["status"] != "Rejected" for col in j["from_column"].split(", ")}
    out = []
    for t in tables:
        if not t["primary_key"] and t["row_count"]:
            out.append({"kind": "key", "about": t["table"], "text": f"What makes a row of {t['table']} unique?"})
        for c in t["columns"]:
            if c["semantic_type"] == "identifier" and t["primary_key"] != [c["name"]] and c["null_pct"] != 100 \
                    and (t["table"], c["name"]) not in linked and t["kind"] != "events":
                out.append({"kind": "join", "about": f"{t['table']}.{c['name']}",
                            "text": f"Which table does {t['table']}.{c['name']} point to?"})
    for e in events:
        if e["state"] == "data_only":
            out.append({"kind": "event", "about": e["name"], "text": f"What fires {e['name']}? No code was found for it."})
        elif e["state"] == "code_only":
            out.append({"kind": "event", "about": e["name"],
                        "text": f"{e['name']} is in the code but not in the data. Is it still tracked?"})
    return out


def review_relationship(cid: str, rid: str, status: str, email: str) -> None:
    t = appdb.onto_relationships
    with appdb.engine().begin() as c:
        n = c.execute(update(t).where((t.c.id == rid) & (t.c.connector_id == cid)).values(status=status, updated_by=email)).rowcount
    if not n:
        raise OntologyError("Relationship not found.")


def review_event(cid: str, name: str, meaning: str | None, status: str | None, email: str) -> None:
    values: dict = {"updated_by": email}
    if meaning is not None:
        values["meaning"] = meaning.strip()[:600]
    if status is not None:
        values["status"] = status
    t = appdb.onto_events
    with appdb.engine().begin() as c:
        n = c.execute(update(t).where((t.c.connector_id == cid) & (t.c.name == name)).values(**values)).rowcount
    if not n:
        raise OntologyError("Event not found.")


def metric_value(rec: dict, mid: str) -> tuple[bool, object]:
    """Run one metric's formula on the warehouse now."""
    m = appdb.get_one(appdb.metrics_table, id=mid)
    if not m or m["org_id"] != tenancy.require() or m["connector_id"] != rec["id"] or not m["sql"]:
        raise OntologyError("Metric not found.")
    allowed: dict[str, set[str]] = {}
    pii: dict[str, set[str]] = {}
    for s in connectors.scope_of(rec):          # today's scope, not the one at inference time
        allowed[s["table"]] = set(s["columns"])
    for c in appdb.get_all(appdb.onto_columns, connector_id=rec["id"]):
        if c["pii"]:
            pii.setdefault(c["table_name"], set()).add(c["column_name"])
    return run_metric(rec, m["sql"], allowed, pii)


def delete_connector(cid: str) -> None:
    """Forget what was inferred from a warehouse, or the code read from a repository."""
    with appdb.engine().begin() as c:
        for t in (appdb.onto_tables, appdb.onto_columns, appdb.onto_relationships, appdb.onto_events, appdb.onto_runs):
            c.execute(delete(t).where(_scoped(t, cid)))
        mt = appdb.metrics_table
        c.execute(delete(mt).where((mt.c.connector_id == cid) & (mt.c.status == "Draft") & (mt.c.updated_by == SYSTEM)))
        c.execute(update(mt).where(mt.c.connector_id == cid).values(sql=None, connector_id=None))
    mine = [r["id"] for r in connectors.list_all()]
    ev = appdb.onto_events
    with appdb.engine().begin() as c:
        for row in c.execute(select(ev).where(ev.c.connector_id.in_(mine))).mappings().all():
            refs = json.loads(row["refs_json"])
            keep = [r for r in refs if r.get("repo_id") != cid]
            if len(keep) != len(refs):
                c.execute(update(ev).where((ev.c.connector_id == row["connector_id"]) & (ev.c.name == row["name"]))
                          .values(refs_json=json.dumps(keep)))
