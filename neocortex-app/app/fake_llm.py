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


# ------------------------------------------------------------------ analyst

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

SHIP_PY = '''import json
f = data["funnel"]
rows = data["bands"]
aov = data["aov"]
comp = f["order_completed"] / f["payment_started"]
n = {}
ab = {}
for band, ctype, cnt, aband in rows:
    n[band + "|" + ctype] = cnt
    ab[band + "|" + ctype] = aband
def rate(band, ctype):
    k = band + "|" + ctype
    return ab.get(k, 0) / n[k] if n.get(k) else 0.0
ship = sum(n.values())
tot_ab = sum(ab.values())
high_n = sum(v for k, v in n.items() if k.startswith("high|"))
high_ab = sum(v for k, v in ab.items() if k.startswith("high|"))
lost = 0.0
for ctype in ("new", "returning"):
    k = "high|" + ctype
    if n.get(k):
        lost += n[k] * max(0.0, rate("high", ctype) - rate("low", ctype)) * comp
out = {
    "shipping_sessions": ship,
    "overall_abandon_pct": round(100 * tot_ab / ship, 1),
    "high_fee_sessions": high_n,
    "high_fee_abandon_pct": round(100 * high_ab / high_n, 1),
    "new_high_fee_abandon_pct": round(100 * rate("high", "new"), 1),
    "new_low_fee_abandon_pct": round(100 * rate("low", "new"), 1),
    "returning_high_fee_abandon_pct": round(100 * rate("high", "returning"), 1),
    "returning_low_fee_abandon_pct": round(100 * rate("low", "returning"), 1),
    "order_completion_pct": round(100 * comp, 1),
    "lost_orders_low": round(lost * 0.6),
    "lost_orders_base": round(lost),
    "lost_orders_high": round(lost * 1.25),
    "aov": round(aov, 2),
    "revenue_low": round(lost * 0.6 * aov),
    "revenue_base": round(lost * aov),
    "revenue_high": round(lost * 1.25 * aov),
}
print(json.dumps(out))
'''

COUPON_PY = '''import json
f = data["funnel"]
tags = data["tags"]
total = sum(t[1] for t in tags)
coupon = sum(t[1] for t in tags if t[0] == "coupon_code_issue")
out = {
    "coupon_tickets": coupon,
    "coupon_ticket_share_pct": round(100 * coupon / total, 1) if total else 0.0,
    "shipping_step_abandon_pct": round(100 * (1 - f["payment_started"] / f["shipping_cost_shown"]), 1),
    "checkout_started_sessions": f["checkout_started"],
}
print(json.dumps(out))
'''


def _ok(res: dict) -> bool:
    return isinstance(res, dict) and "error" not in res


def _py_out(res: dict) -> dict:
    try:
        return json.loads((res.get("stdout") or "{}").strip().splitlines()[-1])
    except (json.JSONDecodeError, IndexError):
        return {}


def _analyst_step(theme: str, hist: list[tuple[str, dict, dict]]):
    i = len(hist)
    r = lambda k: hist[k][2]  # noqa: E731
    if i == 0:
        return ("tool", "get_schema", {})
    if i == 1:
        return ("tool", "run_sql", {"query": FUNNEL_SQL, "purpose": "Funnel: distinct sessions at each step"})
    funnel = {row[0]: row[1] for row in (r(1).get("rows") or [])} if _ok(r(1)) else {}

    if theme == "shipping":
        steps = {
            2: ("run_sql", {"query": BANDS_SQL, "purpose": "Abandonment after the shipping step by fee band and customer type"}),
            3: ("run_sql", {"query": CANCEL_SQL, "purpose": "Cancelled orders by reason"}),
            4: ("run_sql", {"query": AOV_SQL, "purpose": "Average order value"}),
            5: ("run_sql", {"query": TAGS_SQL, "purpose": "Support tickets by tag"}),
            6: ("search_call_notes", {"keywords": ["shipping", "hidden", "last step"], "limit": 5}),
        }
        if i in steps:
            return ("tool", *steps[i])
        if i == 7:
            bands = r(2).get("rows") or []
            aov = (r(4).get("rows") or [[0]])[0][0]
            return ("tool", "run_python", {"code": SHIP_PY, "inputs_json": json.dumps(
                {"funnel": funnel, "bands": bands, "aov": aov})})
        if i == 8:
            p = _py_out(r(7))
            pid = r(7).get("python_id", "P1")
            f = []
            f.append({"id": "F1", "source": "usage", "statement": f"{p.get('overall_abandon_pct')}% of sessions that saw the shipping cost did not continue to payment.",
                      "value": p.get("overall_abandon_pct"), "query_id": pid})
            f.append({"id": "F2", "source": "usage", "statement": f"New customers facing a high fee abandon at {p.get('new_high_fee_abandon_pct')}%, versus {p.get('new_low_fee_abandon_pct')}% with a low fee.",
                      "value": p.get("new_high_fee_abandon_pct"), "query_id": pid})
            f.append({"id": "F3", "source": "usage", "statement": f"{p.get('high_fee_sessions')} sessions saw a high shipping fee (7.00 USD or more).",
                      "value": p.get("high_fee_sessions"), "query_id": pid})
            if _ok(r(4)):
                f.append({"id": "F4", "source": "orders", "statement": f"Average order value is {round((r(4)['rows'][0][0]), 2)} USD.",
                          "value": round(r(4)["rows"][0][0], 2), "query_id": r(4).get("query_id", "Q4")})
            if _ok(r(3)):
                n_ship = next((row[1] for row in r(3)["rows"] if row[0] == "shipping_cost"), None)
                if n_ship is not None:
                    f.append({"id": "F5", "source": "orders", "statement": f"{n_ship} cancelled orders cite shipping cost as the reason.",
                              "value": n_ship, "query_id": r(3).get("query_id", "Q3")})
            if _ok(r(5)):
                n_t = next((row[1] for row in r(5)["rows"] if row[0] == "shipping_cost_surprise"), None)
                if n_t is not None:
                    f.append({"id": "F6", "source": "tickets", "statement": f"{n_t} support tickets are tagged shipping_cost_surprise.",
                              "value": n_t, "query_id": r(5).get("query_id", "Q5")})
            if _ok(r(6)):
                f.append({"id": "F7", "source": "calls", "statement": f"{r(6)['notes_matched']} of {r(6)['notes_scanned']} call notes mention a surprise or hidden shipping cost.",
                          "value": r(6)["notes_matched"], "query_id": r(6).get("call_id", "C1")})
            f.append({"id": "F8", "source": "computed", "statement": f"Estimated lost orders over the period: about {p.get('lost_orders_base')}.",
                      "value": p.get("lost_orders_base"), "query_id": pid})
            f.append({"id": "F9", "source": "computed", "statement": f"Estimated revenue at stake: about {p.get('revenue_base')} USD.",
                      "value": p.get("revenue_base"), "query_id": pid})
            return ("tool", "submit_findings", {"findings": f})
        return ("final", "Findings submitted.")

    # coupon and generic share a flow
    kw = ["coupon", "discount code", "promo"] if theme == "coupon" else ["checkout"]
    steps = {
        2: ("run_sql", {"query": TAGS_SQL, "purpose": "Support tickets by tag"}),
        3: ("search_call_notes", {"keywords": kw, "limit": 5}),
    }
    if i in steps:
        return ("tool", *steps[i])
    if i == 4:
        tags = (r(2).get("rows") or []) if _ok(r(2)) else []
        return ("tool", "run_python", {"code": COUPON_PY, "inputs_json": json.dumps({"funnel": funnel, "tags": tags})})
    if i == 5:
        p = _py_out(r(4))
        pid = r(4).get("python_id", "P1")
        f = []
        if _ok(r(2)):
            f.append({"id": "F1", "source": "tickets", "statement": f"{p.get('coupon_tickets')} tickets are about coupon codes ({p.get('coupon_ticket_share_pct')}% of all tickets).",
                      "value": p.get("coupon_tickets"), "query_id": pid})
        if _ok(r(3)):
            f.append({"id": "F2", "source": "calls", "statement": f"{r(3)['notes_matched']} of {r(3)['notes_scanned']} call notes match these keywords.",
                      "value": r(3)["notes_matched"], "query_id": r(3).get("call_id", "C1")})
        f.append({"id": "F3", "source": "usage", "statement": f"{p.get('shipping_step_abandon_pct')}% of sessions that reach the shipping step do not continue to payment.",
                  "value": p.get("shipping_step_abandon_pct"), "query_id": pid})
        f.append({"id": "F4", "source": "usage", "statement": "The clickstream has no coupon event, so coupon friction cannot be linked to abandonment.",
                  "value": None, "query_id": r(1).get("query_id", "Q1")})
        return ("tool", "submit_findings", {"findings": f})
    return ("final", "Findings submitted.")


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
                py = json.loads(res["rows"][0][0].strip().splitlines()[-1])
                py["_id"] = res["id"]
            except (json.JSONDecodeError, IndexError, KeyError):
                pass
    missing_src = [s for s in ("tickets", "calls") if not any(f["source"] == s for f in findings.values())]
    source_gaps = [g for g in gaps if not g.startswith(("Restricted columns", "Masked columns"))]

    def section(source, title, ids):
        cl = [_claim(findings[i]) for i in ids if i in findings]
        return {"source": source, "title": title, "claims": cl} if cl else None

    if theme == "shipping" and py:
        conf = "High" if not missing_src and not source_gaps else ("Medium" if len(missing_src) <= 1 else "Low")
        reasons = ["Usage, orders, tickets, and calls point the same way."] if not missing_src else \
                  [f"Missing evidence from: {', '.join(missing_src)}."]
        reasons.append("Sizing assumes high-fee sessions would continue at the low-fee rate for the same customer type.")
        evidence = [e for e in (
            section("usage", "Clickstream funnel", ["F1", "F2", "F3"]),
            section("orders", "Orders", ["F4", "F5"]),
            section("tickets", "Support tickets", ["F6"]),
            section("calls", "Sales and CS calls", ["F7"]),
            section("computed", "Computed sizing inputs", ["F8", "F9"])) if e]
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
               {"source": "Orders", "signal": "Cancelled orders cite shipping cost.", "stance": "partly supports" if "F5" in findings else "silent"},
               {"source": "Support tickets", "signal": "Shipping-cost-surprise tickets are a visible share of volume." if "F6" in findings else "No access or no data.",
                "stance": "supports" if "F6" in findings else "silent"},
               {"source": "Calls", "signal": "Customers describe a last-step surprise." if "F7" in findings else "No access or no data.",
                "stance": "supports" if "F7" in findings else "silent"}]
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
        section("tickets", "Support tickets", ["F1"]), section("calls", "Sales and CS calls", ["F2"]),
        section("usage", "Clickstream funnel", ["F3", "F4"])) if e]
    return {
        "verdict": "Inconclusive", "confidence": "Low",
        "confidence_reasons": [inconclusive_reason],
        "headline": "The available data cannot confirm or refute this hypothesis." if theme != "coupon" else
                    "Coupon issues are visible in tickets and calls, but nothing links them to abandonment.",
        "recommendation_summary": "Instrument coupon events in the clickstream before prioritising work on this hypothesis.",
        "hypothesis_as_understood": payload.get("spec", {}).get("claim", payload.get("hypothesis", "")),
        "sizing": {"can_size": False, "reason": inconclusive_reason, "formula": "", "assumptions": [], "claims": []},
        "evidence": evidence,
        "triangulation": [{"source": "Support tickets", "signal": "Coupon tickets exist.", "stance": "partly supports" if "F1" in findings else "silent"},
                          {"source": "Calls", "signal": "Some calls mention coupon friction.", "stance": "partly supports" if "F2" in findings else "silent"},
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
    if "[[ANALYST]]" in system:
        hyp = first_user.split("\n\n")[0].replace("Hypothesis:", "").strip()
        hist = _tool_history(messages)
        kind = _analyst_step(_theme(hyp), hist)
        if kind[0] == "tool":
            return _completion(calls=[(kind[1], kind[2])], messages=messages)
        return _completion(kind[1], messages=messages)
    return _completion("OK", messages=messages)
