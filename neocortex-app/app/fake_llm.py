"""Scripted demo model, served as an OpenAI-compatible endpoint at /fake-llm/v1.

It lets the whole app run, and the UI be reviewed, with no API key. The reasoning here is
scripted (it knows two hypotheses: shipping cost and coupon codes). Everything else is real:
the tools query the real demo database, the sandbox runs real code, redaction and the verifier run,
and the report numbers come from those results.

Set GEMINI_API_KEY (or LLM_MODE=live) to use Gemini 3.8 Flash instead.
"""
from __future__ import annotations

import asyncio
import json
import os
import time
import uuid

from fastapi import APIRouter, Request

router = APIRouter()
PACE_S = float(os.getenv("DEMO_PACE_S", "0.7"))

SHIP_KW = ("ship", "delivery fee", "freight")
COUPON_KW = ("coupon", "discount", "promo", "voucher")


def _text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(p.get("text", "") for p in content if isinstance(p, dict))
    return ""


def _theme(hypothesis: str) -> str:
    h = hypothesis.lower()
    if any(k in h for k in COUPON_KW):
        return "coupon"
    if any(k in h for k in SHIP_KW):
        return "shipping"
    return "generic"


def _completion(content=None, calls=None, messages=None):
    msg = {"role": "assistant", "content": content}
    if calls:
        msg["tool_calls"] = [{"id": f"call_{uuid.uuid4().hex[:12]}", "type": "function",
                              "function": {"name": n, "arguments": json.dumps(a)}} for n, a in calls]
    pt = len(json.dumps(messages or [])) // 4
    ct = len(json.dumps(msg)) // 4
    return {"id": f"chatcmpl-{uuid.uuid4().hex[:10]}", "object": "chat.completion", "created": int(time.time()),
            "model": "scripted-demo-model",
            "choices": [{"index": 0, "message": msg, "finish_reason": "tool_calls" if calls else "stop"}],
            "usage": {"prompt_tokens": pt, "completion_tokens": ct, "total_tokens": pt + ct}}


def _tool_history(messages: list[dict]) -> list[tuple[str, dict, dict]]:
    """[(tool_name, args, parsed_result)] in call order."""
    calls: dict[str, tuple[str, dict]] = {}
    for m in messages:
        for tc in m.get("tool_calls") or []:
            try:
                args = json.loads(tc["function"]["arguments"] or "{}")
            except json.JSONDecodeError:
                args = {}
            calls[tc["id"]] = (tc["function"]["name"], args)
    out = []
    for m in messages:
        if m.get("role") == "tool" and m.get("tool_call_id") in calls:
            name, args = calls[m["tool_call_id"]]
            try:
                res = json.loads(_text(m.get("content")))
            except json.JSONDecodeError:
                res = {"error": "unparseable"}
            out.append((name, args, res))
    return out


# ------------------------------------------------------------------ planner

def _plan(hypothesis: str) -> dict:
    theme = _theme(hypothesis)
    metrics = {"shipping": ["shipping_step_abandonment", "checkout_conversion", "high_shipping_fee", "average_order_value"],
               "coupon": ["checkout_conversion", "shipping_step_abandonment"],
               "generic": ["checkout_conversion"]}[theme]
    return {
        "claim": hypothesis.strip(),
        "metrics": metrics,
        "segments": ["customer_type", "device", "country"] if theme == "shipping" else ["customer_type"],
        "time_window": "2026-09-01 to 2026-11-29",
        "success_test": {
            "shipping": "Abandonment after the shipping step is clearly higher when the fee is high, and tickets and calls repeat the complaint.",
            "coupon": "Coupon-related friction shows up in the clickstream as abandonment, and tickets and calls point the same way.",
            "generic": "The metric moves in the claimed direction across at least two independent sources.",
        }[theme],
        "sources_needed": ["usage", "orders", "tickets", "calls"],
        "ambiguities": [],
    }


# ------------------------------------------------------------------ lead analyst and specialists

FUNNEL_SQL = ("SELECT event_name, COUNT(DISTINCT session_id) AS sessions FROM events "
              "GROUP BY event_name ORDER BY sessions DESC")
BANDS_SQL = (
    "SELECT CASE WHEN s.shipping_fee = 0 THEN 'free' WHEN s.shipping_fee < 7 THEN 'low' ELSE 'high' END AS fee_band, "
    "s.customer_type AS customer_type, COUNT(*) AS shipping_sessions, "
    "SUM(CASE WHEN p.session_id IS NULL THEN 1 ELSE 0 END) AS abandoned "
    "FROM events s LEFT JOIN events p ON p.session_id = s.session_id AND p.event_name = 'payment_started' "
    "WHERE s.event_name = 'shipping_cost_shown' GROUP BY 1, 2 ORDER BY 1, 2")
CANCEL_SQL = ("SELECT cancel_reason, COUNT(*) AS orders FROM orders WHERE status = 'cancelled' "
              "GROUP BY cancel_reason ORDER BY orders DESC")
AOV_SQL = "SELECT AVG(total) AS avg_order_value, COUNT(*) AS orders FROM orders"
TAGS_SQL = ("SELECT tag, COUNT(*) AS tickets, AVG(csat) AS avg_csat FROM support_tickets "
            "GROUP BY tag ORDER BY tickets DESC")

# Code mode scripts: they read through the gateway, keep rows to themselves and print summaries.
ORDERS_CODE = f'''cancel = query({CANCEL_SQL!r}, "Cancelled orders by reason")
aov = query({AOV_SQL!r}, "Average order value")
ship = [r[1] for r in cancel["rows"] if r[0] == "shipping_cost"]
value = aov["rows"][0][0]
save("aov", value)
print(json.dumps({{"aov": round(value, 2), "aov_id": aov["query_id"],
                  "shipping_cancellations": ship[0] if ship else None, "cancel_id": cancel["query_id"]}}))
'''

USAGE_CODE = f'''funnel = query({FUNNEL_SQL!r}, "Funnel: distinct sessions at each step")
f = dict((r[0], r[1]) for r in funnel["rows"])
save("funnel", f)
out = {{"funnel_id": funnel["query_id"], "checkout_started_sessions": f.get("checkout_started"),
       "shipping_step_abandon_pct": round(100 * (1 - f["payment_started"] / f["shipping_cost_shown"]), 1)}}
SHIPPING
print(json.dumps(out))
'''

BANDS_CODE = f'''bands = query({BANDS_SQL!r}, "Abandonment after the shipping step by fee band and customer type")["rows"]
save("bands", bands)
n = dict((b + "|" + c, cnt) for b, c, cnt, a in bands)
ab = dict((b + "|" + c, a) for b, c, cnt, a in bands)
high_n = sum(v for k, v in n.items() if k.startswith("high|"))
high_ab = sum(v for k, v in ab.items() if k.startswith("high|"))
out.update({{"overall_abandon_pct": round(100 * sum(ab.values()) / sum(n.values()), 1), "high_fee_sessions": high_n,
            "high_fee_abandon_pct": round(100 * high_ab / high_n, 1),
            "new_high_fee_abandon_pct": round(100 * ab["high|new"] / n["high|new"], 1),
            "new_low_fee_abandon_pct": round(100 * ab["low|new"] / n["low|new"], 1)}})'''

TAGS_CODE = f'''res = query({TAGS_SQL!r}, "Support tickets by tag")
total = sum(r[1] for r in res["rows"])
count = dict((r[0], r[1]) for r in res["rows"])
coupon = count.get("coupon_code_issue", 0)
print(json.dumps({{"tags_id": res["query_id"], "shipping_tickets": count.get("shipping_cost_surprise"),
                  "coupon_tickets": coupon, "coupon_ticket_share_pct": round(100 * coupon / total, 1) if total else 0.0}}))
'''

SIZE_PY = '''import json
f = data["saved"]["funnel"]
rows = data["saved"]["bands"]
aov = data["saved"]["aov"]
comp = f["order_completed"] / f["payment_started"]
n = dict((b + "|" + c, cnt) for b, c, cnt, a in rows)
ab = dict((b + "|" + c, a) for b, c, cnt, a in rows)
def rate(k):
    return ab.get(k, 0) / n[k] if n.get(k) else 0.0
lost = 0.0
for ctype in ("new", "returning"):
    k = "high|" + ctype
    if n.get(k):
        lost += n[k] * max(0.0, rate(k) - rate("low|" + ctype)) * comp
print(json.dumps({
    "order_completion_pct": round(100 * comp, 1),
    "lost_orders_low": round(lost * 0.6), "lost_orders_base": round(lost), "lost_orders_high": round(lost * 1.25),
    "revenue_low": round(lost * 0.6 * aov), "revenue_base": round(lost * aov), "revenue_high": round(lost * 1.25 * aov),
}))
'''


def _ok(res: dict) -> bool:
    return isinstance(res, dict) and not res.get("error") and res.get("ok") is not False


def _py_out(res: dict) -> dict:
    try:
        return json.loads((res.get("stdout") or "{}").strip().splitlines()[-1])
    except (json.JSONDecodeError, IndexError):
        return {}


def _finding(source: str, statement: str, value, query_id: str) -> dict:
    return {"id": "F", "source": source, "statement": statement, "value": value, "query_id": query_id}


def _submit(findings: list[dict]):
    return ("tool", "submit_findings", {"findings": findings})


def _lead(theme, hist, tools, task):
    order = ["transactions_specialist", "usage_specialist", "support_specialist", "calls_specialist", "sizing_agent"]
    if theme != "shipping":
        order = ["usage_specialist", "support_specialist", "calls_specialist"]
    queue = [t for t in order if t in tools]
    if len(hist) < len(queue):
        return ("tool", queue[len(hist)], {"task": "Find the evidence for and against the hypothesis."})
    return ("final", "The evidence is in.")


def _transactions(theme, hist, tools, task):
    if not hist:
        return ("tool", "get_schema", {})
    if len(hist) == 1:
        return ("tool", "run_code", {"code": ORDERS_CODE})
    if len(hist) == 2:
        p = _py_out(hist[1][2])
        found = []
        if "aov" in p:
            found.append(_finding("orders", f"Average order value is {p['aov']} USD.", p["aov"], p["aov_id"]))
        if p.get("shipping_cancellations") is not None:
            found.append(_finding("orders", f"{p['shipping_cancellations']} cancelled orders cite shipping cost as the reason.",
                                  p["shipping_cancellations"], p["cancel_id"]))
        return _submit(found) if found else ("final", "No order data is available.")
    return ("final", "Order evidence submitted.")


def _usage(theme, hist, tools, task):
    if not hist:
        return ("tool", "get_schema", {})
    if len(hist) == 1:
        return ("tool", "run_code", {"code": USAGE_CODE.replace("SHIPPING\n", (BANDS_CODE + "\n") if theme == "shipping" else "")})
    if len(hist) == 2:
        res = hist[1][2]
        p, pid = _py_out(res), res.get("python_id", "P1")
        if not p:
            return ("final", "No clickstream data is available.")
        if theme == "shipping":
            return _submit([
                _finding("usage", f"{p['overall_abandon_pct']}% of sessions that saw the shipping cost did not continue to payment.",
                         p["overall_abandon_pct"], pid),
                _finding("usage", f"New customers facing a high fee abandon at {p['new_high_fee_abandon_pct']}%, versus {p['new_low_fee_abandon_pct']}% with a low fee.",
                         p["new_high_fee_abandon_pct"], pid),
                _finding("usage", f"{p['high_fee_sessions']} sessions saw a high shipping fee (7.00 USD or more).",
                         p["high_fee_sessions"], pid)])
        return _submit([
            _finding("usage", f"{p['shipping_step_abandon_pct']}% of sessions that reach the shipping step do not continue to payment.",
                     p["shipping_step_abandon_pct"], pid),
            _finding("usage", "The clickstream has no coupon event, so coupon friction cannot be linked to abandonment.",
                     None, p["funnel_id"])])
    return ("final", "Usage evidence submitted.")


def _support(theme, hist, tools, task):
    if not hist:
        return ("tool", "get_schema", {}) if "get_schema" in tools else ("final", "No ticket table is available.")
    if len(hist) == 1:
        return ("tool", "run_code", {"code": TAGS_CODE})
    if len(hist) == 2:
        p = _py_out(hist[1][2])
        if theme == "shipping" and p.get("shipping_tickets") is not None:
            return _submit([_finding("tickets", f"{p['shipping_tickets']} support tickets are tagged shipping_cost_surprise.",
                                     p["shipping_tickets"], p["tags_id"])])
        if theme != "shipping" and "coupon_tickets" in p:
            return _submit([_finding("tickets", f"{p['coupon_tickets']} tickets are about coupon codes ({p['coupon_ticket_share_pct']}% of all tickets).",
                                     p["coupon_tickets"], p["tags_id"])])
        return ("final", "No ticket data is available.")
    return ("final", "Support evidence submitted.")


def _calls(theme, hist, tools, task):
    if not hist:
        kw = {"shipping": ["shipping", "hidden", "last step"], "coupon": ["coupon", "discount code", "promo"],
              "generic": ["checkout"]}[theme]
        return ("tool", "search_call_notes", {"keywords": kw, "limit": 5})
    if len(hist) == 1 and _ok(hist[0][2]):
        r = hist[0][2]
        what = "a surprise or hidden shipping cost" if theme == "shipping" else "these keywords"
        return _submit([_finding("calls", f"{r['notes_matched']} of {r['notes_scanned']} call notes mention {what}.",
                                 r["notes_matched"], r.get("call_id", "C1"))])
    return ("final", "Call evidence submitted.")


def _sizing(theme, hist, tools, task):
    if not hist:
        return ("tool", "run_python", {"code": SIZE_PY, "inputs_json": "{}"})
    if len(hist) == 1 and _ok(hist[0][2]):
        p, pid = _py_out(hist[0][2]), hist[0][2].get("python_id", "P1")
        return _submit([
            _finding("computed", f"Estimated lost orders over the period: about {p['lost_orders_base']}.", p["lost_orders_base"], pid),
            _finding("computed", f"Estimated revenue at stake: about {p['revenue_base']} USD.", p["revenue_base"], pid)])
    return ("final", "The data does not support a size estimate.")


STEPS = {"[[LEAD]]": _lead, "[[TRANSACTIONS]]": _transactions, "[[USAGE]]": _usage, "[[SUPPORT]]": _support,
         "[[CALLS]]": _calls, "[[SIZING]]": _sizing}


# ------------------------------------------------------------------ writer

def _claim(f: dict) -> dict:
    return {"text": f["statement"], "value": f.get("value"), "query_id": f["query_id"]}


def _write_report(payload: dict) -> dict:
    theme = _theme(payload.get("hypothesis", ""))
    findings = {f["id"]: f for f in payload.get("findings", [])}
    gaps = payload.get("access_gaps", [])
    results = payload.get("results", [])
    py = {}
    for res in results:
        if res.get("kind") == "python" and res.get("rows"):
            try:
                out = json.loads(res["rows"][0][0].strip().splitlines()[-1])
                if "lost_orders_base" in out:          # the sizing computation, not a specialist's summary
                    py = {**out, "_id": res["id"]}
            except (json.JSONDecodeError, IndexError, KeyError, TypeError):
                pass
    missing_src = [s for s in ("tickets", "calls") if not any(f["source"] == s for f in findings.values())]
    source_gaps = [g for g in gaps if not g.startswith(("Restricted columns", "Masked columns"))]

    have = {f["source"] for f in findings.values()}

    def section(source, title):
        cl = [_claim(f) for f in findings.values() if f["source"] == source]
        return {"source": source, "title": title, "claims": cl} if cl else None

    if theme == "shipping" and py:
        conf = "High" if not missing_src and not source_gaps else ("Medium" if len(missing_src) <= 1 else "Low")
        reasons = ["Usage, orders, tickets, and calls point the same way."] if not missing_src else \
                  [f"Missing evidence from: {', '.join(missing_src)}."]
        reasons.append("Sizing assumes high-fee sessions would continue at the low-fee rate for the same customer type.")
        evidence = [e for e in (
            section("usage", "Clickstream funnel"),
            section("orders", "Orders"),
            section("tickets", "Support tickets"),
            section("calls", "Sales and CS calls"),
            section("computed", "Computed sizing inputs")) if e]
        sz = {
            "can_size": True, "reason": "Excess abandonment in high-fee sessions, scaled to orders and revenue.",
            "unit_orders": {"low": py["lost_orders_low"], "base": py["lost_orders_base"], "high": py["lost_orders_high"]},
            "unit_revenue": {"low": py["revenue_low"], "base": py["revenue_base"], "high": py["revenue_high"]},
            "formula": "High-fee shipping sessions x (abandonment with high fee minus with low fee, per customer type) x order completion rate x average order value. Low and high cases scale the base by 0.6 and 1.25.",
            "assumptions": ["High-fee sessions would otherwise continue at the low-fee rate for the same customer type.",
                            "Order completion after payment start stays at its observed rate.",
                            "Low and high cases are judgement ranges, not statistical intervals."],
            "claims": [
                {"text": "Lost orders, low case", "value": py["lost_orders_low"], "query_id": py["_id"]},
                {"text": "Lost orders, base case", "value": py["lost_orders_base"], "query_id": py["_id"]},
                {"text": "Lost orders, high case", "value": py["lost_orders_high"], "query_id": py["_id"]},
                {"text": "Revenue at stake, low case (USD)", "value": py["revenue_low"], "query_id": py["_id"]},
                {"text": "Revenue at stake, base case (USD)", "value": py["revenue_base"], "query_id": py["_id"]},
                {"text": "Revenue at stake, high case (USD)", "value": py["revenue_high"], "query_id": py["_id"]}],
        }
        tri = [{"source": "Clickstream", "signal": "Abandonment jumps for high-fee sessions, most for new customers.", "stance": "supports"},
               {"source": "Orders", "signal": "Cancelled orders cite shipping cost.", "stance": "partly supports" if any("cite shipping cost" in f["statement"] for f in findings.values()) else "silent"},
               {"source": "Support tickets", "signal": "Shipping-cost-surprise tickets are a visible share of volume." if "tickets" in have else "No access or no data.",
                "stance": "supports" if "tickets" in have else "silent"},
               {"source": "Calls", "signal": "Customers describe a last-step surprise." if "calls" in have else "No access or no data.",
                "stance": "supports" if "calls" in have else "silent"}]
        recs = [
            {"title": "Show an estimated shipping cost on the product and cart pages",
             "impact": "Targets the high-fee segment, led by first-time customers in CA, DE, and AU.",
             "effort": "Estimate: 1 to 2 sprints (shipping estimate service, cart UI).",
             "risks": "Abandonment may move earlier in the funnel. Estimates must match final fees.",
             "validation": "A/B test the estimator on the cart page for first-time customers in high-fee countries. Success is a higher share continuing to payment."},
            {"title": "Test a country-specific free-shipping threshold",
             "impact": "Raises basket size and removes the fee for more high-fee sessions.",
             "effort": "Estimate: 1 sprint plus finance sign-off.",
             "risks": "Margin impact. Needs a cost model.",
             "validation": "Pilot a lower threshold in one country for four weeks and compare conversion and margin."}]
        lim = ["Observational data. The sizing is a counterfactual estimate, not a measured lift.",
               "Customer type and fee band are not randomised. Other differences between segments may contribute.",
               "Demo dataset is synthetic."] + gaps
        verdict = "Supported" if not missing_src else "Partially supported"
        return {
            "verdict": verdict, "confidence": conf, "confidence_reasons": reasons,
            "headline": f"Late shipping-cost reveal costs about {py['lost_orders_base']} orders (about {py['revenue_base']} USD) over the 90-day window.",
            "recommendation_summary": "Show shipping cost earlier, starting with first-time customers in high-fee countries, and validate with an A/B test before a full rollout.",
            "hypothesis_as_understood": payload.get("spec", {}).get("claim", payload.get("hypothesis", "")),
            "sizing": sz, "evidence": evidence, "triangulation": tri, "recommendations": recs, "limitations": lim,
        }

    # coupon, generic, or shipping without usable computation
    inconclusive_reason = ("The clickstream has no coupon event, so coupon friction cannot be linked to abandonment."
                           if theme == "coupon" else
                           "The scripted demo model only knows the shipping-cost and coupon-code hypotheses. Use a Gemini key for open questions.")
    evidence = [e for e in (
        section("tickets", "Support tickets"), section("calls", "Sales and CS calls"),
        section("usage", "Clickstream funnel")) if e]
    return {
        "verdict": "Inconclusive", "confidence": "Low",
        "confidence_reasons": [inconclusive_reason],
        "headline": "The available data cannot confirm or refute this hypothesis." if theme != "coupon" else
                    "Coupon issues are visible in tickets and calls, but nothing links them to abandonment.",
        "recommendation_summary": "Instrument coupon events in the clickstream before prioritising work on this hypothesis.",
        "hypothesis_as_understood": payload.get("spec", {}).get("claim", payload.get("hypothesis", "")),
        "sizing": {"can_size": False, "reason": inconclusive_reason, "formula": "", "assumptions": [], "claims": []},
        "evidence": evidence,
        "triangulation": [{"source": "Support tickets", "signal": "Coupon tickets exist.", "stance": "partly supports" if "tickets" in have else "silent"},
                          {"source": "Calls", "signal": "Some calls mention coupon friction.", "stance": "partly supports" if "calls" in have else "silent"},
                          {"source": "Clickstream", "signal": "No coupon step is tracked.", "stance": "silent"}],
        "recommendations": [{"title": "Add coupon_applied and coupon_failed events", "impact": "Makes the hypothesis testable.",
                             "effort": "Estimate: under 1 sprint.", "risks": "Low.",
                             "validation": "Re-run this hypothesis after two weeks of new events."}],
        "limitations": [inconclusive_reason, "Demo dataset is synthetic."] + gaps,
    }


# ------------------------------------------------------------------ endpoint

@router.post("/fake-llm/v1/chat/completions")
async def chat(request: Request):
    await asyncio.sleep(PACE_S)  # lets the live timeline be watched in the UI
    body = await request.json()
    messages = body.get("messages", [])
    system = " ".join(_text(m.get("content")) for m in messages if m.get("role") in ("system", "developer"))
    users = [_text(m.get("content")) for m in messages if m.get("role") == "user"]
    first_user = users[0] if users else ""

    if "[[PLANNER]]" in system:
        return _completion(json.dumps(_plan(first_user)), messages=messages)
    if "[[WRITER]]" in system:
        try:
            payload = json.loads(first_user)
        except json.JSONDecodeError:
            payload = {"hypothesis": first_user}
        return _completion(json.dumps(_write_report(payload)), messages=messages)
    tools = [t.get("function", {}).get("name") for t in body.get("tools") or []]
    for marker, step in STEPS.items():
        if marker in system:
            hyp = first_user.split("Hypothesis:", 1)[-1].split("\n\n")[0].strip()
            kind = step(_theme(hyp), _tool_history(messages), tools, first_user)
            if kind[0] == "tool":
                return _completion(calls=[(kind[1], kind[2])], messages=messages)
            return _completion(kind[1], messages=messages)
    return _completion("OK", messages=messages)
