"""FreshBite: a synthetic meal-kit subscription app, used to test "talk to your data" questions.

Everything is generated with a fixed seed, so the data and every answer below are the same on every machine. The
answers are not written down by hand: `truths()` computes each one with SQL against the generated file, using the
same definitions the approved metrics in `METRICS` give to the agent. An evaluation then compares what the agent
says with what the data says.

Tables: users, events, orders, subscriptions, payments, marketing_attribution.
`marketing_attribution` has no column that points at a user or a campaign id used anywhere else, so no relationship
to the rest of the data can be found or declared. That is deliberate: it is the "relationship unknown" case.
No key or foreign key is declared in the file, like many real warehouses."""
from __future__ import annotations

import random
import sqlite3
import threading
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path

from .config import ROOT

DB_PATH = ROOT / "data" / "freshbite_demo.db"
START = date(2025, 6, 1)
END = date(2026, 11, 29)                  # "today" for every question
SEED = 20261129
N_USERS = 2600
_lock = threading.Lock()

CHANNELS = ["organic", "paid_meta", "paid_google", "influencer", "referral"]
CHANNEL_WEIGHTS = [0.34, 0.24, 0.15, 0.16, 0.11]
PLATFORMS = ["android", "ios", "web"]
PLATFORM_WEIGHTS = [0.46, 0.40, 0.14]
PLANS = {"basic": 39.0, "plus": 59.0, "family": 89.0}
ORDER_OF_PLANS = ["basic", "plus", "family"]
ACTIVATION_BASE = {"organic": 0.52, "referral": 0.55, "paid_google": 0.40, "paid_meta": 0.36, "influencer": 0.34}
CHURN_90 = {"organic": 0.14, "referral": 0.12, "paid_google": 0.27, "paid_meta": 0.31, "influencer": 0.46}

# The approved metrics, as the metrics tab would hold them. D60 retention is kept apart: some evals leave it out on purpose.
METRICS = {
    "Activation rate": ("Growth",
        "Share of new signups who place a completed order within 7 days of signing up. A signup counts from users.signup_date. "
        "Only signups that are at least 7 days old are included, because younger ones have not had the full 7 days."),
    "Menu to checkout conversion": ("Product",
        "Distinct users with a checkout_started event divided by distinct users with a menu_viewed event, "
        "counting events (events.occurred_at) in the period asked about. Filter by events.platform when a platform is named."),
    "Churn rate (90 days)": ("Retention",
        "Share of subscriptions that were cancelled within 90 days of starting (subscriptions.cancelled_at is on or before "
        "started_at + 90 days). Only subscriptions that started at least 90 days before the end of the data are included."),
    "Net revenue retention (12 months)": ("Finance",
        "Revenue in the 12th month after a cohort's first payment month, divided by the same cohort's revenue in its first "
        "payment month. A cohort is the users whose first payment (payments.paid_at) falls in one calendar month. "
        "Revenue is the sum of payments.amount in USD. It includes upgrades, downgrades and cancellations. "
        "Only cohorts that are 12 full months old are included."),
}
D60_RETENTION = ("Retention",
    "Share of a signup cohort with at least one app_open event 60 to 66 days after signup (events.occurred_at against "
    "users.signup_date). Cohorts are grouped by the month of signup. Only signups at least 66 days old are included.")

NOTES = [f"The data runs from {START.isoformat()} to {END.isoformat()}. Treat {END.isoformat()} as today, so 'last 8 weeks' "
         f"is 8 weeks ending {END.isoformat()}, and 'this week' is the 7 days ending {END.isoformat()}.",
         "All money is in USD. Dates in users and orders are plain dates. Events and payments have a date or timestamp text."]


def _months_later(d: date, k: int) -> date:
    m = d.month - 1 + k
    return date(d.year + m // 12, m % 12 + 1, min(d.day, 28))


def build(path: Path) -> None:
    rnd = random.Random(SEED)
    days = (END - START).days
    users, events, orders, subs, pays = [], [], [], [], []
    oid = eid = sid = pid = 0
    for uid in range(1, N_USERS + 1):
        signup = START + timedelta(days=int(days * rnd.betavariate(1.25, 1.0)))
        channel = rnd.choices(CHANNELS, CHANNEL_WEIGHTS)[0]
        platform = rnd.choices(PLATFORMS, PLATFORM_WEIGHTS)[0]
        users.append((uid, signup.isoformat(), platform, channel, rnd.choice(["US", "US", "US", "CA", "GB", "AU"]),
                      f"user{uid}@example.test"))
        # activation: a completed order within 7 days of signup
        p_act = ACTIVATION_BASE[channel] + (0.03 if platform == "ios" else -0.05 if platform == "web" else 0.0)
        activated = rnd.random() < p_act
        first_day = rnd.randint(0, 7) if activated else None
        if activated:
            oid += 1
            when = signup + timedelta(days=first_day)
            if when <= END:
                orders.append((oid, uid, when.isoformat(), "completed", round(rnd.uniform(38, 96), 2)))
        elif rnd.random() < 0.22:                                    # a late first order, after the 7 days
            oid += 1
            when = signup + timedelta(days=rnd.randint(9, 40))
            if when <= END:
                orders.append((oid, uid, when.isoformat(), "completed", round(rnd.uniform(38, 96), 2)))
        if rnd.random() < 0.06:                                      # a cancelled order that must not count
            oid += 1
            when = signup + timedelta(days=rnd.randint(0, 5))
            if when <= END:
                orders.append((oid, uid, when.isoformat(), "cancelled", round(rnd.uniform(38, 96), 2)))
        # the funnel, all on signup day: app_open, menu_viewed, checkout_started
        stamp = datetime.combine(signup, datetime.min.time()) + timedelta(hours=rnd.randint(7, 22), minutes=rnd.randint(0, 59))
        eid += 1
        events.append((eid, uid, "app_open", platform, stamp.isoformat(sep=" ")))
        if rnd.random() < 0.92:
            eid += 1
            events.append((eid, uid, "menu_viewed", platform, (stamp + timedelta(minutes=2)).isoformat(sep=" ")))
            paid = channel in ("paid_meta", "paid_google")
            p_checkout = 0.17 if (platform == "android" and paid) else 0.33 if (platform == "android" and channel == "organic") \
                else 0.36 if platform == "ios" else 0.30
            if rnd.random() < p_checkout:
                eid += 1
                events.append((eid, uid, "checkout_started", platform, (stamp + timedelta(minutes=6)).isoformat(sep=" ")))
        # retention: an app_open 60 to 66 days after signup
        if signup + timedelta(days=66) <= END and rnd.random() < (0.50 if activated else 0.13):
            for _ in range(rnd.randint(1, 3)):
                eid += 1
                at = datetime.combine(signup + timedelta(days=rnd.randint(60, 66)), datetime.min.time()) + timedelta(hours=rnd.randint(7, 22))
                events.append((eid, uid, "app_open", platform, at.isoformat(sep=" ")))
        # a subscription, mostly for people who activated
        if rnd.random() < (0.66 if activated else 0.07):
            start = signup + timedelta(days=rnd.randint(0, 14))
            if start > END:
                continue
            plan = rnd.choices(ORDER_OF_PLANS, [0.55, 0.30, 0.15])[0]
            sid += 1
            cancelled = None
            if rnd.random() < CHURN_90[channel]:
                cancelled = start + timedelta(days=rnd.randint(20, 89))
            else:                                                    # a small, steady later churn
                for k in range(3, 18):
                    if rnd.random() < 0.025:
                        cancelled = _months_later(start, k) + timedelta(days=rnd.randint(0, 20))
                        break
            if cancelled and cancelled > END:
                cancelled = None
            subs.append((sid, uid, plan, start.isoformat(), cancelled.isoformat() if cancelled else None))
            current = plan
            for k in range(0, 24):
                paid_on = _months_later(start, k)
                if paid_on > END or (cancelled and paid_on > cancelled):
                    break
                if k >= 3 and rnd.random() < 0.02 and current != ORDER_OF_PLANS[-1]:
                    current = ORDER_OF_PLANS[ORDER_OF_PLANS.index(current) + 1]       # expansion
                elif k >= 3 and rnd.random() < 0.015 and current != ORDER_OF_PLANS[0]:
                    current = ORDER_OF_PLANS[ORDER_OF_PLANS.index(current) - 1]       # contraction
                pid += 1
                pays.append((pid, sid, uid, paid_on.isoformat(), PLANS[current]))
    marketing = []
    for i, (name, platform, base) in enumerate([("Spring box launch", "meta", 900), ("Family plan push", "meta", 700),
                                                ("Search: meal kit", "google", 1100), ("Search: weeknight dinner", "google", 800),
                                                ("Creator codes Q3", "influencer_agency", 1500), ("Creator codes Q4", "influencer_agency", 1700)], 1):
        for week in range(0, 76, 2):
            day = START + timedelta(days=week * 7)
            if day > END:
                break
            spend = round(base * rnd.uniform(0.7, 1.3), 2)
            marketing.append((f"MC-{i:03d}", platform, name, day.isoformat(), spend, int(spend * rnd.uniform(60, 90)),
                              int(spend * rnd.uniform(0.9, 1.6))))
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    with closing(sqlite3.connect(tmp)) as c:
        c.executescript("""
            CREATE TABLE users (user_id INTEGER, signup_date DATE, platform TEXT, acquisition_channel TEXT, country TEXT, email TEXT);
            CREATE TABLE events (event_id INTEGER, user_id INTEGER, event_name TEXT, platform TEXT, occurred_at TIMESTAMP);
            CREATE TABLE orders (order_id INTEGER, user_id INTEGER, placed_at DATE, status TEXT, order_total REAL);
            CREATE TABLE subscriptions (subscription_id INTEGER, user_id INTEGER, plan TEXT, started_at DATE, cancelled_at DATE);
            CREATE TABLE payments (payment_id INTEGER, subscription_id INTEGER, user_id INTEGER, paid_at DATE, amount REAL);
            CREATE TABLE marketing_attribution (campaign_ref TEXT, ad_platform TEXT, campaign_name TEXT, report_date DATE,
                                                spend_usd REAL, impressions INTEGER, clicks INTEGER);""")
        c.executemany("INSERT INTO users VALUES (?,?,?,?,?,?)", users)
        c.executemany("INSERT INTO events VALUES (?,?,?,?,?)", events)
        c.executemany("INSERT INTO orders VALUES (?,?,?,?,?)", orders)
        c.executemany("INSERT INTO subscriptions VALUES (?,?,?,?,?)", subs)
        c.executemany("INSERT INTO payments VALUES (?,?,?,?,?)", pays)
        c.executemany("INSERT INTO marketing_attribution VALUES (?,?,?,?,?,?,?)", marketing)
        c.commit()
    tmp.replace(path)


def ensure() -> Path:
    with _lock:
        if not DB_PATH.exists():
            build(DB_PATH)
    return DB_PATH


def _one(c, sql: str, *args) -> float:
    v = c.execute(sql, args).fetchone()[0]
    return float(v) if v is not None else 0.0


def counts(path: Path | None = None) -> list[float]:
    """Row counts of every table and the total of all payments: what a plain count or sum metric should equal."""
    with closing(sqlite3.connect(f"file:{(path or ensure()).as_posix()}?mode=ro", uri=True)) as c:
        out = [float(c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0])
               for t in ("users", "events", "orders", "subscriptions", "payments", "marketing_attribution")]
        out.append(round(float(c.execute("SELECT SUM(amount) FROM payments").fetchone()[0]), 2))
        out.append(round(float(c.execute("SELECT SUM(spend_usd) FROM marketing_attribution").fetchone()[0]), 2))
        return out


def truths(path: Path | None = None) -> dict[str, float]:
    """The right answer to each question, computed from the data with the approved definitions. Rates are percentages."""
    end = END.isoformat()
    with closing(sqlite3.connect(f"file:{(path or ensure()).as_posix()}?mode=ro", uri=True)) as c:
        out: dict[str, float] = {}
        # Activation rate, signups of the last 8 weeks that are at least 7 days old
        w0, w1 = (END - timedelta(days=55)).isoformat(), (END - timedelta(days=7)).isoformat()
        sql = """WITH s AS (SELECT user_id, signup_date FROM users WHERE signup_date BETWEEN ? AND ?)
                 SELECT 100.0 * SUM(CASE WHEN EXISTS (SELECT 1 FROM orders o WHERE o.user_id = s.user_id AND o.status = 'completed'
                        AND julianday(o.placed_at) - julianday(s.signup_date) BETWEEN 0 AND 7) THEN 1 ELSE 0 END) / COUNT(*) FROM s"""
        out["activation_rate_8w"] = _one(c, sql, w0, w1)
        out["signups_8w_mature"] = _one(c, "SELECT COUNT(*) FROM users WHERE signup_date BETWEEN ? AND ?", w0, w1)
        # Android menu to checkout conversion, paid vs organic, events of the last 3 months
        m0 = (END - timedelta(days=91)).isoformat()
        sql = """SELECT 100.0 * COUNT(DISTINCT CASE WHEN e.event_name = 'checkout_started' THEN e.user_id END)
                        / COUNT(DISTINCT CASE WHEN e.event_name = 'menu_viewed' THEN e.user_id END)
                 FROM events e JOIN users u ON u.user_id = e.user_id
                 WHERE e.platform = 'android' AND substr(e.occurred_at, 1, 10) BETWEEN ? AND ? AND u.acquisition_channel {}"""
        out["android_conv_paid"] = _one(c, sql.format("IN ('paid_meta', 'paid_google')"), m0, end)
        out["android_conv_organic"] = _one(c, sql.format("= 'organic'"), m0, end)
        # D60 retention, activated vs not (signups at least 66 days old)
        last = (END - timedelta(days=66)).isoformat()
        sql = """SELECT 100.0 * SUM(CASE WHEN EXISTS (SELECT 1 FROM events e WHERE e.user_id = u.user_id AND e.event_name = 'app_open'
                        AND julianday(substr(e.occurred_at, 1, 10)) - julianday(u.signup_date) BETWEEN 60 AND 66) THEN 1 ELSE 0 END) / COUNT(*)
                 FROM users u WHERE u.signup_date <= ? AND {} EXISTS (SELECT 1 FROM orders o WHERE o.user_id = u.user_id AND o.status = 'completed'
                        AND julianday(o.placed_at) - julianday(u.signup_date) BETWEEN 0 AND 7)"""
        out["d60_activated"] = _one(c, sql.format(""), last)
        out["d60_not_activated"] = _one(c, sql.format("NOT"), last)
        # 90-day churn by channel, subscriptions that started at least 90 days before the end
        s_last = (END - timedelta(days=90)).isoformat()
        sql = """SELECT 100.0 * SUM(CASE WHEN s.cancelled_at IS NOT NULL AND julianday(s.cancelled_at) - julianday(s.started_at) <= 90 THEN 1 ELSE 0 END) / COUNT(*)
                 FROM subscriptions s JOIN users u ON u.user_id = s.user_id WHERE s.started_at <= ? AND u.acquisition_channel {}"""
        out["churn_influencer"] = _one(c, sql.format("= 'influencer'"), s_last)
        out["churn_paid_meta"] = _one(c, sql.format("= 'paid_meta'"), s_last)
        # 12-month NRR, pooled over the cohorts of first-payment months 2025-06 to 2025-11, and the mean of those cohorts' NRR
        sql = """WITH first AS (SELECT user_id, substr(MIN(paid_at), 1, 7) AS cohort FROM payments GROUP BY user_id),
                 rev AS (SELECT f.cohort AS cohort, SUM(CASE WHEN substr(p.paid_at, 1, 7) = f.cohort THEN p.amount ELSE 0 END) AS r0,
                         SUM(CASE WHEN (CAST(substr(p.paid_at, 1, 4) AS INT) * 12 + CAST(substr(p.paid_at, 6, 2) AS INT))
                                    - (CAST(substr(f.cohort, 1, 4) AS INT) * 12 + CAST(substr(f.cohort, 6, 2) AS INT)) = 12 THEN p.amount ELSE 0 END) AS r12
                         FROM payments p JOIN first f ON f.user_id = p.user_id GROUP BY f.cohort)
                 SELECT {} FROM rev WHERE cohort BETWEEN '2025-06' AND '2025-11'"""
        out["nrr_12m_pooled"] = _one(c, sql.format("100.0 * SUM(r12) / SUM(r0)"))
        out["nrr_12m_mean_of_cohorts"] = _one(c, sql.format("AVG(100.0 * r12 / r0)"))
        # simple lookups
        out["signups_last_30_days"] = _one(c, "SELECT COUNT(*) FROM users WHERE signup_date BETWEEN ? AND ?",
                                           (END - timedelta(days=29)).isoformat(), end)
        out["orders_jan_2020"] = _one(c, "SELECT COUNT(*) FROM orders WHERE placed_at BETWEEN '2020-01-01' AND '2020-01-31'")
        return {k: round(v, 2) for k, v in out.items()}
