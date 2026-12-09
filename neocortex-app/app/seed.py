"""Synthetic "NovaCart" dataset with a planted, known problem.

Planted finding: shipping cost is only revealed at the checkout shipping step. When the fee is
7.99 or more, first-time customers abandon far more often. Support tickets and call notes
(Granola-shaped fixtures) echo the same complaint, plus a decoy theme (coupon codes).
Ground truth is computed from the generated rows and saved, so reports can be scored.
"""
from __future__ import annotations

import json
import random
import string
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import (
    Column, DateTime, Float, Integer, MetaData, String, Table, Text, create_engine, text,
)

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
START = datetime(2026, 9, 1)
DAYS = 90
N_CUSTOMERS = 3000
N_SESSIONS = 20000
FEES = {"US": 4.99, "CA": 7.99, "UK": 6.99, "DE": 8.99, "AU": 9.99}
COUNTRY_W = [("US", 0.46), ("UK", 0.18), ("DE", 0.14), ("CA", 0.12), ("AU", 0.10)]
FREE_OVER = 75.0
HIGH_FEE = 7.0  # fees at or above this count as "high" (CA, DE, AU)

FIRST = ["Ava", "Liam", "Noah", "Emma", "Mia", "Lucas", "Zoe", "Ethan", "Isla", "Owen", "Nora", "Leo",
         "Aria", "Eli", "Maya", "Kai", "Ruby", "Finn", "Ella", "Jude", "Cora", "Theo", "Lena", "Omar",
         "Priya", "Diego", "Yuki", "Amara", "Sven", "Chloe"]
LAST = ["Smith", "Garcia", "Nguyen", "Patel", "Kim", "Brown", "Muller", "Rossi", "Tanaka", "Cohen",
        "Silva", "Novak", "Hughes", "Okafor", "Larsen", "Dubois", "Evans", "Khan", "Reyes", "Walsh"]

md = MetaData()
customers = Table(
    "customers", md,
    Column("id", Integer, primary_key=True), Column("name", String(80)), Column("email", String(120)),
    Column("country", String(2)), Column("signup_date", String(10)),
)
sessions = Table(
    "sessions", md,
    Column("id", Integer, primary_key=True), Column("customer_id", Integer), Column("started_at", DateTime),
    Column("device", String(10)), Column("country", String(2)), Column("customer_type", String(10)),
)
events = Table(
    "events", md,
    Column("id", Integer, primary_key=True), Column("session_id", Integer), Column("customer_id", Integer),
    Column("event_name", String(40)), Column("ts", DateTime), Column("event_date", String(10)),
    Column("device", String(10)), Column("customer_type", String(10)), Column("country", String(2)),
    Column("shipping_fee", Float), Column("cart_value", Float),
)
orders = Table(
    "orders", md,
    Column("id", Integer, primary_key=True), Column("session_id", Integer), Column("customer_id", Integer),
    Column("created_at", DateTime), Column("created_date", String(10)), Column("status", String(20)),
    Column("subtotal", Float), Column("shipping_fee", Float), Column("total", Float),
    Column("cancel_reason", String(40)),
)
support_tickets = Table(
    "support_tickets", md,
    Column("id", Integer, primary_key=True), Column("customer_id", Integer), Column("created_at", DateTime),
    Column("created_date", String(10)), Column("channel", String(10)), Column("tag", String(40)),
    Column("subject", String(160)), Column("body", Text), Column("status", String(12)), Column("csat", Integer),
)

TICKET_TEMPLATES = {
    "shipping_cost_surprise": [
        ("Shipping cost appeared at the last step",
         "Hi, this is {name} ({email}). I added everything to my cart and only saw a {fee} shipping charge on the final step. "
         "I nearly left. Please show shipping earlier. You can reach me on {phone}."),
        ("Unexpected shipping fee",
         "I did not expect to pay {fee} for shipping. It was not shown on the product or cart page. Order ref {order}. "
         "Reply to {email}."),
        ("Why is shipping so high?",
         "Shipping to my country is {fee}. I only found out after entering my address. I almost abandoned my cart."),
    ],
    "coupon_code_issue": [
        ("Coupon code not working", "My code SAVE10 is rejected at checkout. My email is {email}."),
        ("Promo code field confusing", "I cannot find where to enter my discount code. Call me on {phone}."),
    ],
    "delivery_delay": [
        ("Order is late", "Order {order} has not arrived. Tracking has not updated. Contact: {email}."),
        ("Where is my parcel?", "It has been two weeks. I am {name}. Please check order {order}."),
    ],
    "payment_failed": [
        ("Payment declined", "My card ending 4242 was declined twice at {email}. Please help."),
    ],
    "wrong_item": [("Received the wrong item", "I got a different product than I ordered. Order {order}.")],
    "other": [("General question", "Do you ship gift cards? My email is {email}.")],
}
TICKET_COUNTS = {"shipping_cost_surprise": 240, "coupon_code_issue": 190, "delivery_delay": 280,
                 "payment_failed": 150, "wrong_item": 90, "other": 120}


def _fee_label(country_fee: float) -> str:
    return f"${country_fee:.2f}"


def _phone(r: random.Random) -> str:
    return f"({r.randint(200, 989)}) {r.randint(200, 989)}-{r.randint(1000, 9999)}"


def _pick_country(r: random.Random) -> str:
    x, acc = r.random(), 0.0
    for c, w in COUNTRY_W:
        acc += w
        if x <= acc:
            return c
    return "US"


def generate(engine) -> dict:
    r = random.Random(42)
    md.drop_all(engine)
    md.create_all(engine)

    cust_rows = []
    for cid in range(1, N_CUSTOMERS + 1):
        f, l = r.choice(FIRST), r.choice(LAST)
        cust_rows.append({
            "id": cid, "name": f"{f} {l}", "email": f"{f}.{l}{cid}@example.test".lower(),
            "country": _pick_country(r),
            "signup_date": (START - timedelta(days=r.randint(0, 700))).date().isoformat(),
        })

    sess_rows, ev_rows, order_rows = [], [], []
    ev_id = order_id = 0
    # Tally used for ground truth.
    seg = {}  # (customer_type, device, band) -> [n_shipping_shown, n_continue]
    order_totals = []

    def add_event(sid, cid, name, ts, device, ctype, country, fee=None, cart=None):
        nonlocal ev_id
        ev_id += 1
        ev_rows.append({
            "id": ev_id, "session_id": sid, "customer_id": cid, "event_name": name, "ts": ts,
            "event_date": ts.date().isoformat(), "device": device, "customer_type": ctype,
            "country": country, "shipping_fee": fee, "cart_value": cart,
        })

    for sid in range(1, N_SESSIONS + 1):
        c = r.choice(cust_rows)
        ctype = "new" if r.random() < 0.46 else "returning"
        device = "mobile" if r.random() < 0.62 else "desktop"
        country = c["country"]
        ts = START + timedelta(seconds=r.randint(0, DAYS * 86400 - 3600))
        sess_rows.append({"id": sid, "customer_id": c["id"], "started_at": ts, "device": device,
                          "country": country, "customer_type": ctype})
        add_event(sid, c["id"], "product_viewed", ts, device, ctype, country)
        if r.random() >= 0.34:
            continue
        t = ts + timedelta(seconds=r.randint(20, 400))
        cart = round(min(260.0, max(12.0, r.lognormvariate(4.0, 0.55))), 2)
        add_event(sid, c["id"], "add_to_cart", t, device, ctype, country, cart=cart)
        if r.random() >= 0.60:
            continue
        t += timedelta(seconds=r.randint(10, 200))
        add_event(sid, c["id"], "checkout_started", t, device, ctype, country, cart=cart)
        fee = 0.0 if cart >= FREE_OVER else FEES[country]
        t += timedelta(seconds=r.randint(10, 90))
        add_event(sid, c["id"], "shipping_cost_shown", t, device, ctype, country, fee=fee, cart=cart)
        if fee == 0.0:
            p = 0.88
            band = "free"
        elif fee < HIGH_FEE:
            p = 0.80
            band = "low"
        else:
            p = 0.50 if ctype == "new" else 0.74
            band = "high"
        if device == "mobile":
            p -= 0.04
        cont = r.random() < p
        seg.setdefault((ctype, device, band), [0, 0])
        seg[(ctype, device, band)][0] += 1
        seg[(ctype, device, band)][1] += int(cont)
        if not cont:
            continue
        t += timedelta(seconds=r.randint(10, 120))
        add_event(sid, c["id"], "payment_started", t, device, ctype, country, fee=fee, cart=cart)
        if r.random() >= 0.93:
            continue
        t += timedelta(seconds=r.randint(20, 200))
        add_event(sid, c["id"], "order_completed", t, device, ctype, country, fee=fee, cart=cart)
        order_id += 1
        total = round(cart + fee, 2)
        order_totals.append(total)
        roll = r.random()
        if roll < 0.90:
            status, reason = "delivered", None
        elif roll < 0.96:
            status = "cancelled"
            reason = r.choices(["changed_mind", "shipping_cost", "late_delivery", "payment_issue"],
                               weights=[4, 4 if fee >= HIGH_FEE else 1, 2, 1])[0]
        else:
            status, reason = "refunded", None
        order_rows.append({
            "id": order_id, "session_id": sid, "customer_id": c["id"], "created_at": t,
            "created_date": t.date().isoformat(), "status": status, "subtotal": cart,
            "shipping_fee": fee, "total": total, "cancel_reason": reason,
        })

    # Tickets
    tickets, tid = [], 0
    for tag, n in TICKET_COUNTS.items():
        for _ in range(n):
            tid += 1
            c = r.choice(cust_rows)
            subj, body = r.choice(TICKET_TEMPLATES[tag])
            body = body.format(name=c["name"], email=c["email"], phone=_phone(r),
                               fee=_fee_label(FEES[c["country"]]), order=f"NC-{r.randint(10000, 99999)}")
            created = START + timedelta(seconds=r.randint(0, DAYS * 86400 - 60))
            csat = r.choices([1, 2, 3, 4, 5], weights=[4, 3, 2, 1, 1] if tag == "shipping_cost_surprise" else [1, 1, 2, 3, 3])[0]
            tickets.append({
                "id": tid, "customer_id": c["id"], "created_at": created, "created_date": created.date().isoformat(),
                "channel": r.choice(["email", "chat"]), "tag": tag, "subject": subj, "body": body,
                "status": r.choice(["solved", "solved", "open", "pending"]), "csat": csat,
            })

    with engine.begin() as conn:
        for table, rows in ((customers, cust_rows), (sessions, sess_rows), (events, ev_rows),
                            (orders, order_rows), (support_tickets, tickets)):
            for i in range(0, len(rows), 5000):
                conn.execute(table.insert(), rows[i:i + 5000])
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_events_session ON events (session_id)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_events_name ON events (event_name)"))

    # ---- ground truth, computed from the generated data ----
    def rate(ctype, device, band):
        n, k = seg.get((ctype, device, band), [0, 0])
        return (k / n) if n else 0.0, n

    lost_orders = 0.0
    affected_sessions = 0
    for ctype in ("new", "returning"):
        for device in ("mobile", "desktop"):
            r_high, n_high = rate(ctype, device, "high")
            r_low, _ = rate(ctype, device, "low")
            affected_sessions += n_high
            lost_orders += max(0.0, (r_low - r_high)) * n_high * 0.93
    aov = sum(order_totals) / len(order_totals)
    total_shipping_shown = sum(v[0] for v in seg.values())
    total_continue = sum(v[1] for v in seg.values())
    high_n = sum(v[0] for k, v in seg.items() if k[2] == "high")
    high_k = sum(v[1] for k, v in seg.items() if k[2] == "high")
    new_high_n = sum(v[0] for k, v in seg.items() if k[2] == "high" and k[0] == "new")
    new_high_k = sum(v[1] for k, v in seg.items() if k[2] == "high" and k[0] == "new")
    truth = {
        "period_days": DAYS,
        "sessions": N_SESSIONS,
        "shipping_step_sessions": total_shipping_shown,
        "overall_abandonment_after_shipping": round(1 - total_continue / total_shipping_shown, 4),
        "high_fee_sessions": high_n,
        "high_fee_abandonment": round(1 - high_k / high_n, 4),
        "new_customer_high_fee_abandonment": round(1 - new_high_k / new_high_n, 4),
        "estimated_lost_orders_90d": round(lost_orders, 1),
        "average_order_value": round(aov, 2),
        "estimated_lost_revenue_90d": round(lost_orders * aov, 0),
        "shipping_cost_surprise_tickets": TICKET_COUNTS["shipping_cost_surprise"],
        "note": "Counterfactual: high-fee sessions continue at the low-fee rate for the same customer type and device.",
    }
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "ground_truth.json").write_text(json.dumps(truth, indent=2), encoding="utf-8")
    write_granola_fixture(r, cust_rows)
    return truth


# ---------------------------------------------------------------- Granola-shaped fixtures

def _note_id(r: random.Random) -> str:
    return "not_" + "".join(r.choices(string.ascii_letters + string.digits, k=14))


CALL_THEMES = {
    "shipping": [
        ("I was ready to buy, but the shipping fee only showed up on the last step. {fee} to my country. "
         "I almost closed the tab. If it had been on the cart page I would have decided faster."),
        ("My team tried the checkout on mobile. We did not see shipping until after the address was entered. "
         "Two people gave up because it felt like a hidden charge."),
    ],
    "coupon": [("The discount code box is hard to find. I typed the code in the wrong field twice.")],
    "delivery": [("Delivery took longer than the estimate on the site. Tracking did not update for days.")],
    "positive": [("The product quality is great. We reorder every month and checkout is usually smooth.")],
}


def write_granola_fixture(r: random.Random, cust_rows: list[dict]) -> None:
    plan = ["shipping"] * 7 + ["coupon"] * 3 + ["delivery"] * 3 + ["positive"] * 1
    notes = []
    owners = [("Priya Shah", "priya.shah@novacart.test"), ("Marcus Lee", "marcus.lee@novacart.test")]
    for i, theme in enumerate(plan):
        owner = r.choice(owners)
        c = r.choice(cust_rows)
        created = START + timedelta(days=r.randint(0, DAYS - 1), hours=r.randint(8, 17))
        phrase = r.choice(CALL_THEMES[theme]).format(fee=_fee_label(FEES[c["country"]]))
        phone = _phone(r)
        turns = [
            (owner[0], "me", "microphone", f"Thanks for joining, {c['name']}. What has your experience been like recently?"),
            (c["name"], "them", "speaker", phrase),
            (owner[0], "me", "microphone", "That is helpful. Can I follow up by email to confirm the details?"),
            (c["name"], "them", "speaker", f"Sure, use {c['email']} or call me on {phone}."),
        ]
        transcript, t0 = [], 0.0
        for name, attr, src, txt in turns:
            dur = max(4.0, len(txt) / 14)
            transcript.append({"speaker": {"source": src, "attribution": attr, "name": name}, "text": txt,
                               "start_time": round(t0, 1), "end_time": round(t0 + dur, 1)})
            t0 += dur + 1
        summary = {
            "shipping": "Customer reports surprise shipping cost at the last checkout step and nearly abandoned.",
            "coupon": "Customer struggled to find the discount code field.",
            "delivery": "Customer reports delivery slower than promised and stale tracking.",
            "positive": "Happy repeat customer. No blockers.",
        }[theme]
        notes.append({
            "id": _note_id(r), "object": "note", "title": f"CS call with {c['name']}",
            "owner": {"name": owner[0], "email": owner[1]},
            "created_at": created.isoformat() + "Z", "updated_at": created.isoformat() + "Z", "deleted_at": None,
            "web_url": f"https://notes.granola.ai/d/fixture-{i + 1}",
            "attendees": [{"name": owner[0], "email": owner[1]}, {"name": c["name"], "email": c["email"]}],
            "summary_text": summary, "summary_markdown": summary,
            "theme": theme,  # fixture-only field, never exposed to the model
            "transcript": transcript,
        })
    (DATA_DIR / "granola_fixture.json").write_text(json.dumps(notes, indent=2), encoding="utf-8")


def run(engine) -> dict:
    return generate(engine)


if __name__ == "__main__":
    from .config import settings
    print(json.dumps(run(create_engine(settings.data_database_url)), indent=2))
