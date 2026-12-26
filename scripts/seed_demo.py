"""Fill a new, empty database with made-up data, for screenshots and for trying the app.

    FD_DB_PATH=/tmp/fd-demo.db python -m scripts.seed_demo

Every person, fund, institution and amount here is invented, and the prices come from a
formula. It needs no network, and it refuses to touch a database that already has anything in it.
"""
import math
import sys
from datetime import date

from app import db, gains, logic
from app.db import now, set_setting, transaction

PEOPLE = ("Demo One", "Demo Two")
MONTHS = 13  # of history, the last one being today

# name, bucket, portfolio, institution, balance a year ago and today (ILS)
TYPED = [
    ("Demo Savings Account", "emergency", "", "Example Bank", 40_000, 60_000),
    ("Demo Hishtalmut", "hishtalmut", "", "Example Provident House", 50_000, 75_000),
    ("Demo Pension", "pension", "", "Example Pension House", 160_000, 200_000),
]
# name, ticker, bucket, portfolio, institution, units a year ago and today, price today (ILS), target %, market, currency
PRICED = [
    ("Demo World Stocks", "DEMO-WORLD", "long_term", "", "Example Broker", 600, 1_000, 100, 60, "global", "USD"),
    ("Demo Local Stocks", "DEMO-LOCAL", "long_term", "", "Example Broker", 300, 400, 100, 20, "israel", "ILS"),
    ("Demo Bonds", "DEMO-BONDS", "long_term", "", "Example Broker", 250, 350, 100, 20, "bonds", "ILS"),
    ("Demo IRA Stocks", "DEMO-IRA", "long_term", "ira", "Example Broker", 400, 500, 100, 100, "us_large", "USD"),
    ("Demo Deposit Fund", "DEMO-CASH", "short_term", "", "Example Broker", 200, 450, 100, 100, "cash", "ILS"),
]
GOALS = [("Demo Holiday", "short_term", 60_000, 2), ("Demo Retirement", "long_term", 1_000_000, 20)]  # ..., years from now
SAVED = {"long_term": 4_000, "short_term": 2_000}  # each approved month


def month_starts(today: date) -> list[date]:
    """The first of each of the last MONTHS - 1 months, then today."""
    last = today.year * 12 + today.month - 1 - (today.day == 1)  # on the 1st, today already is this month's first
    return [date(m // 12, m % 12 + 1, 1) for m in range(last - MONTHS + 2, last + 1)] + [today]


def price(today_price: float, step: int) -> float:
    """Ends at today_price, from 8% lower a year earlier, with a small wave on the way."""
    left = MONTHS - 1 - step
    return round(today_price * (1 - 0.08 * left / (MONTHS - 1) + 0.015 * math.sin(left)), 2)


def seed(conn, today: date | None = None) -> None:
    today = today or date.today()
    if any(conn.execute(f"SELECT 1 FROM {t} LIMIT 1").fetchone() for t in ("users", "accounts", "goals", "snapshots", "audit_log")):
        raise ValueError("this database already has data in it; demo data only goes into a new one")
    days = month_starts(today)
    with transaction(conn):
        for name in PEOPLE:
            conn.execute("INSERT INTO users (id, name, created_at) VALUES (new_id(), ?, ?)", (name, now()))
        for key, value in {"setup_done": days[0].isoformat(), "monthly_expenses": "1500000",
                           "pension_monthly_contribution": "200000", "years_to_retirement": "20"}.items():
            set_setting(conn, key, value)
        for name, bucket, amount, years in GOALS:
            conn.execute("INSERT INTO goals (id, name, bucket, target_amount, target_date) VALUES (new_id(), ?, ?, ?, ?)",
                         (name, bucket, amount * 100, f"{today.year + years}-12-31"))
        for name, bucket, portfolio, institution, before, after in TYPED:
            acc = conn.execute("INSERT INTO accounts (id, name, bucket, portfolio, institution) VALUES (new_id(), ?, ?, ?, ?)",
                               (name, bucket, portfolio, institution)).lastrowid
            for step, day in enumerate(days):
                balance = before + (after - before) * step // (MONTHS - 1)
                logic.record_balance(conn, acc, balance * 100, on_date=day.isoformat())
        for name, symbol, bucket, portfolio, institution, before, after, today_price, target, market, currency in PRICED:
            acc = conn.execute(
                "INSERT INTO accounts (id, name, symbol, bucket, portfolio, institution, price_source, shares, target_pct, "
                "exposure_market, exposure_currency) VALUES (new_id(), ?, ?, ?, ?, ?, 'yahoo', ?, ?, ?, ?)",
                (name, symbol, bucket, portfolio, institution, after, target, market, currency)).lastrowid
            invested = units = 0
            for step, day in enumerate(days):
                now_units, p = before + (after - before) * step // (MONTHS - 1), price(today_price, step)
                invested, units = invested + round((now_units - units) * p * 100), now_units
                conn.execute("INSERT INTO market_data (source, symbol, date, kind, value, currency, fetched_at) "
                             "VALUES ('yahoo', ?, ?, 'price', ?, 'ILS', ?)", (symbol, day.isoformat(), p, now()))
                logic.record_balance(conn, acc, round(units * p * 100), on_date=day.isoformat())
            conn.execute("UPDATE accounts SET invested = ? WHERE id = ?", (invested, acc))
    gains.set_up(conn)
    people = conn.execute("SELECT id, name FROM users ORDER BY id").fetchall()
    # The 11 months before this one: this month's session is still to do.
    for day in [d for d in days if d < today.replace(day=1)][2 - MONTHS:]:
        session = logic.get_or_create_session(conn, day.strftime("%Y-%m"))
        logic.save_plan(conn, session, sum(SAVED.values()) * 100, {b: a * 100 for b, a in SAVED.items()}, {}, "", PEOPLE[0])
        logic.approve(conn, session, people[0]["id"], people[0]["name"])


def main() -> None:
    conn = db.connect()
    db.init(conn)
    try:
        seed(conn)
    except ValueError as exc:
        sys.exit(f"Nothing changed: {exc}.")
    print(f"Demo data is in {db.db_path()}. To sign in: python -m app.cli invite \"{PEOPLE[0]}\"")


if __name__ == "__main__":
    main()
