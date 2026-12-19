"""Starter questions for the analysis page, written from the warehouse that is picked.

They come from what NeoCortex already knows about that warehouse: the tables in scope, how they join, the
columns that hold amounts and dates, and the approved metrics. Nothing is sent to a model and nothing is queried,
so they appear at once, and they only name tables and columns the people asking can reach.

A few demo warehouses have hand-written questions, because their answers are known and checked.
"""
from __future__ import annotations

from . import connectors, ontology

LIMIT = 6

_NOVACART = [
    {"tag": "Funnel", "text": "Checkout drop-off is driven by shipping costs that appear too late in the flow."},
    {"tag": "Voice of customer", "text": "Coupon code confusion is a major reason customers abandon checkout."},
    {"tag": "Ask your data", "text": "Which customer segment has the highest repeat purchase rate?", "live": True},
]
_WWI = [
    {"tag": "Breakdown", "text": "Which customer category brought in the most invoiced revenue?"},
    {"tag": "Trend", "text": "How has monthly invoiced revenue changed across the years in the data?"},
    {"tag": "Products", "text": "Which stock items earn the highest gross profit, and are any sold at a loss?"},
    {"tag": "Hypothesis", "text": "Customers in a buying group place larger orders than independent customers."},
    {"tag": "Hypothesis", "text": "Most orders are invoiced within one day, so fulfilment is not slowing our sales."},
    {"tag": "Purchasing", "text": "Which suppliers provide the most stock items, and how concentrated is our purchasing?"},
]
CURATED = {"demo_warehouse": _NOVACART, "wwi_sample": _WWI}


def _clean(items: list[dict], live: bool) -> list[dict]:
    return [{"tag": s["tag"], "text": s["text"]} for s in items if live or not s.get("live")]


def _amount(t: dict) -> dict | None:
    return next((c for c in t["columns"] if c["semantic_type"] == "amount" and not c["pii"] and c["null_pct"] != 100), None)


_PLURAL_ALREADY = {"people", "staff", "children", "men", "women", "data", "media", "series", "species"}


def _many(table: str) -> str:
    """The table's subject in the plural, whether the table is named in the singular (claim) or the plural (claims, people)."""
    phrase = ontology.humanize(table).lower()
    last = phrase.split()[-1]
    return phrase if last in _PLURAL_ALREADY or last.endswith("s") else ontology.plural(phrase)


def _says(text: str, name: str) -> bool:
    """True when the column's own name already says the table's subject, so repeating it would read badly."""
    return any(w in ontology.words(text) for w in ontology.words(ontology.singular(name)))


def generated(rec: dict) -> list[dict]:
    """Questions built from the model of this warehouse, most useful first. May be empty before the model is inferred."""
    exposed = connectors.exposure_of(rec)
    view = ontology.view(rec)
    tables = {t["table"]: t for t in view["tables"] if t["table"] in exposed and t["row_count"] != 0}
    for t in tables.values():
        allowed = set(exposed[t["table"]])
        t["columns"] = [c for c in t["columns"] if c["name"] in allowed]
    out: list[dict] = []

    def add(tag: str, text: str) -> None:
        if text not in {o["text"] for o in out}:
            out.append({"tag": tag, "text": text})

    def when(t: dict) -> bool:
        return any(c["semantic_type"] in ("date", "timestamp") and c["null_pct"] != 100 for c in t["columns"])

    links: dict[str, list[str]] = {}
    for j in view["relationships"]:
        if j["status"] != "Rejected" and j["from_table"] in tables and j["to_table"] in tables:
            links.setdefault(j["from_table"], []).append(j["to_table"])
    facts = sorted((t for t in tables.values() if t["kind"] in ("entity", "link") and when(t) and links.get(t["table"])),
                   key=lambda t: (not any(c["semantic_type"] == "amount" for c in t["columns"]),
                                  -len(links[t["table"]]), -(t["row_count"] or 0), t["table"]))

    metrics = [m for m in view["metrics"] if m["status"] == "Approved" and m["sql"]] \
        or [m for m in view["metrics"] if m["sql"] and not m["name"].lower().startswith("number of")]
    if metrics:
        add("Metric", f"Show {metrics[0]['name'][:1].lower() + metrics[0]['name'][1:]} month by month for the last year.")

    for f in facts[:2]:
        many = _many(f["table"])
        amount = _amount(f)
        col = ontology.humanize(amount["name"]).lower() if amount else ""
        add("Trend", f"How has the sum of {col} changed month over month?" if amount
            else f"How has the number of {many} changed month over month?")
        dim = tables[links[f["table"]][0]]
        if dim["table"] != f["table"]:
            dim_many = _many(dim["table"])
            what = col if amount else many
            add("Breakdown", f"Rank {dim_many} by {what} and show the top 10.")
            add("Hypothesis", f"A small share of {dim_many} accounts for most of the {what}.")
        one = ontology.singular(f["table"])
        if amount and one != f["table"] and not _says(col, f["table"]):
            add("Hypothesis", f"The average {col} per {ontology.humanize(one).lower()} has risen over the past year.")

    events = next((t for t in tables.values() if t["kind"] == "events"), None)
    named = sorted(view["events"], key=lambda e: -(e["count"] or 0))
    if events and len(named) >= 2:
        a, b = named[0]["name"], named[1]["name"]
        add("Funnel", f"Most users who fire '{a}' go on to fire '{b}'.")
        add("Events", "Which product events are fired most often, and how has their volume changed?")

    for t in sorted(tables.values(), key=lambda t: -(t["row_count"] or 0)):
        if t["kind"] == "events":
            continue
        cat = next((c for c in t["columns"] if c["semantic_type"] == "category" and not c["pii"] and c["null_pct"] != 100
                    and 1 < (c["distinct"] or 0) <= 12), None)
        if cat and not _says(ontology.humanize(cat["name"]), t["table"]):
            add("Breakdown", f"How do {_many(t['table'])} split by {ontology.humanize(cat['name']).lower()}?")
    return out


def fallback(rec: dict) -> list[dict]:
    """Before the model exists: questions that only need the name and the tables in scope."""
    names = sorted(connectors.exposure_of(rec))
    if not names:
        return []
    out = [{"tag": "Explore", "text": f"Give me an overview of the data in {rec['name']}: what it covers and how recent it is."},
           {"tag": "Explore", "text": "Which tables hold the most rows, and what does each of them describe?"}]
    if len(names) > 1:
        out.append({"tag": "Relationships", "text": f"How are {_many(names[0])} and {_many(names[1])} related?"})
    return out


def for_warehouse(rec: dict, live: bool) -> list[dict]:
    """Up to six starter questions for one warehouse. A mix of kinds, never twice the same."""
    if rec["kind"] in CURATED:
        return _clean(CURATED[rec["kind"]], live)[:LIMIT]
    try:
        items = generated(rec)
    except Exception:  # noqa: BLE001 - starters are a convenience, they must never stop the page from loading
        items = []
    if len(items) < 3:
        items += fallback(rec)
    # one of each kind first, so the list is varied, then the rest in order
    seen: set[str] = set()
    first = [s for s in items if not (s["tag"] in seen or seen.add(s["tag"]))]
    rest = [s for s in items if s not in first]
    return (first + rest)[:LIMIT]
