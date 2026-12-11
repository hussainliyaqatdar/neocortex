"""Server-side report export, so the export permission is enforced and audited (FR-R3 action level)."""
from __future__ import annotations


def report_markdown(d: dict) -> str:
    r, s, v = d["report"], d["report"]["sizing"], d["verification"]
    m = [f"# {r['headline']}", "",
         f"**{r['verdict']}** · {r['confidence']} confidence · {v['verified']}/{v['total_claims']} numbers verified", "",
         f"Hypothesis: {d['hypothesis']}", "", r["recommendation_summary"], ""]
    if s.get("can_size") and s.get("unit_orders"):
        m += ["## Impact sizing", "", "| Case | Lost orders | Revenue (USD) |", "|---|---|---|"]
        m += [f"| {k} | {s['unit_orders'][k]} | {s['unit_revenue'][k]} |" for k in ("low", "base", "high")]
        m += ["", s.get("formula", ""), ""]
    m += ["## Evidence", ""]
    for e in r["evidence"]:
        m += [f"### {e['title']}"] + [f"- {c['text']} [{c['query_id']}]" for c in e["claims"]] + [""]
    m += ["## Recommendations", ""]
    for i, x in enumerate(r["recommendations"], 1):
        m.append(f"{i}. **{x['title']}**. Impact: {x['impact']} Effort: {x['effort']} Risks: {x['risks']} Validate: {x['validation']}")
    m += ["", "## Limitations", ""] + [f"- {x}" for x in r["limitations"]]
    if r.get("access_gaps"):
        m += ["", "## Access notes", ""] + [f"- {x}" for x in r["access_gaps"]]
    return "\n".join(m) + "\n"
