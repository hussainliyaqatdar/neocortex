"""Score the inferred semantic model of the ACME demo warehouse against the benchmark's own references.

    python evals/run_ontology_eval.py

References (all from data.world's cwd-benchmark-data, Apache 2.0):
- primary and foreign keys declared in ACME_small.ddl (the demo warehouse declares none, so they must be inferred),
- join conditions in the R2RML mapping,
- the benchmark's SQL answers, compared with the values of the inferred metrics,
- the classes of the OWL ontology.
Event meanings are checked against the sample app the events were written for.

No model is used: this measures the rules alone. Exit code 1 if a floor below is missed."""
from __future__ import annotations

import asyncio
import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FLOORS = {"primary keys": 0.9, "joins, recall": 0.9, "joins, precision": 0.8, "metric values": 1.0, "events": 0.9}
# The DDL points these at tables that have no data file; the key they mean lives in the table on the right.
MISSING_PARENTS = {"claim_payment": "claim_amount", "claim_reserve": "claim_amount", "policy_coverage_part": "policy"}

# event -> (file in the sample app, how it is fired)
EVENTS = {
    "quote_started": ("src/quote/QuoteForm.jsx", "click"),
    "quote_completed": ("src/quote/QuoteForm.jsx", "form submit"),
    "policy_purchased": ("src/quote/Checkout.jsx", "click"),
    "payment_failed": ("src/quote/Checkout.jsx", "error"),
    "claim_form_started": ("src/claims/ClaimForm.jsx", "page or screen view"),
    "claim_submitted": ("src/claims/ClaimForm.jsx", "form submit"),
    "document_upload_failed": ("src/claims/ClaimForm.jsx", "code path"),
    "claim_status_viewed": ("src/claims/ClaimStatus.jsx", "page or screen view"),
}


def ddl_keys(text: str) -> tuple[dict, list]:
    pks, fks = {}, []
    for block in re.split(r"(?i)create\s+table", text)[1:]:
        table = re.match(r"\s*(\w+)", block).group(1).lower()
        cols = lambda s: [c.split()[0].lower() for c in s.split(",")]
        pk = re.search(r"(?i)primary\s+key\s*\(([^)]*)\)", block)
        if pk:
            pks[table] = cols(pk.group(1))
        for m in re.finditer(r"(?i)foreign\s+key\s*\(([^)]*)\)\s*references\s+(\w+)\s*\(([^)]*)\)", block):
            fks.append((table, cols(m.group(1)), m.group(2).lower(), cols(m.group(3))))
    return pks, fks


def mapping_joins(text: str) -> list[tuple]:
    found = re.findall(r"join\s+\w+\s+(?:\w+\s+)?on\s+(\w+)\.(\w+)\s*=\s*(\w+)\.(\w+)", text, re.I)
    aliases = {"ar": "assessment_result"}
    return [(aliases.get(a.lower(), a.lower()), b.lower(), aliases.get(c.lower(), c.lower()), d.lower()) for a, b, c, d in found]


def benchmark_sql(text: str, question: str) -> str:
    for block in text.split("\n\n"):
        if "dwt:SqlQuery" in block and f'dct:description   "{question}"' in block:
            raw = re.search(r'QandA:queryText\s+"((?:[^"\\]|\\.)*)"', block).group(1)
            return raw.replace("\\n", "\n").replace('\\"', '"')
    raise LookupError(question)


def measure(rec: dict) -> dict:
    """Score the inferred model of the ACME warehouse `rec` (already inferred, inside an organization) against the references.
    Returns the scores as (right, total) pairs, with notes on what was missed."""
    from app import connectors, ontology
    from app.acme_demo import SOURCE
    view = ontology.view(rec)
    values = {m["name"]: ontology.metric_value(rec, m["id"])[1] for m in view["metrics"]}
    warehouse = connectors.instance(rec)
    columns = {t["table"]: {c["name"] for c in t["columns"]} for t in view["tables"]}
    scores: dict[str, tuple[int, int]] = {}
    notes: list[str] = []

    def has(table, cols):
        return table in columns and set(cols) <= columns[table]

    ddl = (SOURCE / "ACME_small.ddl").read_text(encoding="utf-8", errors="replace")
    pks, fks = ddl_keys(ddl)
    got_pk = {t["table"]: t["primary_key"] for t in view["tables"]}
    checkable = {t: k for t, k in pks.items() if has(t, k)}
    # a composite key counts when the part that is an id was found
    ok = [t for t, k in checkable.items() if got_pk[t] == k or (len(k) > 1 and set(got_pk[t]) & set(k)
                                                               and any("identifier" in c for c in got_pk[t]))]
    scores["primary keys"] = (len(ok), len(checkable))
    notes += [f"key of {t}: expected {k}, got {got_pk[t]}" for t, k in checkable.items() if t not in ok]

    refs: dict[frozenset, str] = {}
    unreachable = []
    for table, cols, to, to_cols in fks:
        to = MISSING_PARENTS.get(to, to)
        pairs = [(c, p) for c, p in zip(cols, to_cols) if has(table, [c]) and has(to, [p])]
        if not pairs:
            unreachable.append(f"{table}.{','.join(cols)} -> {to}")
            continue
        c, p = next((x for x in pairs if "identifier" in x[0]), pairs[0])
        if (table, c) == (to, p):
            continue                    # the DDL has a column that "refers" to itself
        refs[frozenset({(table, c), (to, p)})] = f"{table}.{c} -> {to}.{p}"
    for a, b, c, d in mapping_joins((SOURCE / "mapping.r2rml").read_text(encoding="utf-8")):
        if has(a, [b]) and has(c, [d]):
            refs.setdefault(frozenset({(a, b), (c, d)}), f"{a}.{b} = {c}.{d}")
    got = {frozenset({(j["from_table"], j["from_column"]), (j["to_table"], j["to_column"])}): j
           for j in view["relationships"] if j["from_table"] != "app_events"}
    found = [k for k in refs if k in got]
    scores["joins, recall"] = (len(found), len(refs))
    notes += [f"join missed: {v}" for k, v in refs.items() if k not in got]
    # Precision is judged where a reference is complete: the DDL lists every foreign key of the tables it has.
    # A join from any other table is right or unverified, never counted as wrong or as right by assumption.
    judged = [k for k, j in got.items() if k in refs or j["from_table"] in pks]
    scores["joins, precision"] = (sum(k in refs for k in judged), len(judged))
    notes += [f"join not in the references: {got[k]['from_table']}.{got[k]['from_column']} -> "
              f"{got[k]['to_table']}.{got[k]['to_column']} ({got[k]['confidence']})" for k in judged if k not in refs]
    silent = [f"{j['from_table']}.{j['from_column']} -> {j['to_table']}" for k, j in got.items() if k not in judged]

    sql = (SOURCE / "acme-benchmark.ttl").read_text(encoding="utf-8")

    def answer(question):
        return warehouse.query(benchmark_sql(sql, question), 100, 30)["rows"]

    by_claim = answer("What are the loss payment, loss reserve, expense payment, expense reserve amount by claim number?")
    expected = {"Number of claims": answer("How many claims do we have?")[0][0],
                "Number of policies": len(answer("How many policies do we have?"))}
    first = answer("How many policies do we have?")
    if len(first) == 1:
        expected["Number of policies"] = first[0][0]
    for i, name in enumerate(("loss payment", "loss reserve", "expense payment", "expense reserve"), 1):
        expected[f"Total {name} amount"] = sum(r[i] for r in by_claim)
    right = [n for n, v in expected.items() if values.get(n) == v]
    scores["metric values"] = (len(right), len(expected))
    notes += [f"metric {n}: benchmark says {v}, inferred metric gives {values.get(n, 'no such metric')}"
              for n, v in expected.items() if n not in right]

    events = {e["name"]: e for e in view["events"]}
    good = [n for n, (file, how) in EVENTS.items()
            if n in events and events[n]["refs"] and events[n]["refs"][0]["file"] == file and events[n]["fired_on"] == how]
    scores["events"] = (len(good), len(EVENTS))
    notes += [f"event {n}: expected {EVENTS[n]}" for n in EVENTS if n not in good]

    classes = re.findall(r"^in:(\w+) rdf:type owl:Class", (SOURCE / "insurance.ttl").read_text(encoding="utf-8"), re.M)
    entities = {re.sub(r"[^a-z]", "", t["entity"].lower()) for t in view["tables"]}
    matched = [c for c in classes if c.lower() in entities]
    return {"scores": scores, "notes": notes, "silent": silent, "unreachable": unreachable,
            "classes": (len(matched), len(classes), [c for c in classes if c not in matched])}


def rates(scores: dict[str, tuple[int, int]]) -> dict[str, float]:
    return {k: (n / total if total else 0.0) for k, (n, total) in scores.items()}


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="nc_onto_")
    os.environ.update({"APP_DATABASE_URL": f"sqlite:///{Path(tmp, 'app.db').as_posix()}", "LLM_MODE": "fake",
                       "GEMINI_API_KEY": "", "LANGFUSE_PUBLIC_KEY": "", "LANGFUSE_SECRET_KEY": ""})
    sys.path.insert(0, str(ROOT))
    from app import appdb, connectors, ontology, tenancy

    appdb.init()
    with tenancy.use("eval"):
        rec = connectors.create("acme_demo", "ACME", {}, "manual", {"email": "eval@neocortex.test"})
        asyncio.run(ontology.infer(rec, "eval", lambda _: None))
        got = measure(rec)
    scores, notes, silent, unreachable = got["scores"], got["notes"], got["silent"], got["unreachable"]
    matched_n, classes_n, unmatched = got["classes"]

    print(f"{'Measure':<20}{'Result':>10}{'Floor':>8}")
    failed = False
    for name, (n, total) in scores.items():
        rate = n / total if total else 0.0
        failed |= rate < FLOORS[name]
        print(f"{name:<20}{f'{n}/{total}':>10}{FLOORS[name]:>8.0%}")
    print(f"{'ontology classes':<20}{f'{matched_n}/{classes_n}':>10}{'none':>8}   "
          f"not tables of their own: {', '.join(unmatched) or 'none'}")
    for n in notes:
        print("  -", n)
    if silent:
        print(f"Not verified, the references say nothing ({len(silent)}):", "; ".join(silent))
    if unreachable:
        print("Not scored, the data file lacks the column or table:", "; ".join(unreachable))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
