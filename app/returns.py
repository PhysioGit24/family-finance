"""Our actual money-weighted annual return per portfolio, compared with the S&P 500.

XIRR (money-weighted return) on the real cash-flow history: each approved month's
allocation into a bucket is an outflow (money going in), today's value is the final
inflow. The benchmark uses the *same* deposit dates and amounts, as if each one had
bought the S&P 500 instead - so the comparison is fair (it isn't affected by when we
happened to add money).

Pension and Keren Hishtalmut are payroll-driven with no logged contribution amounts,
so their "return" is simply the fund's own published return (reusing
projection.bucket_annual_yield), clearly not a money-weighted figure of ours.
"""
from bisect import bisect_right
from datetime import date, timedelta
from operator import itemgetter

from . import estimates, history, projection

BENCHMARK_SYMBOL = "SPY"
MIN_MONTHS_HISTORY = 3


def xirr(flows: list[tuple[date, float]], guess: float = 0.1) -> float | None:
    """Money-weighted annual return for irregular cash flows (dates, amounts) -
    negative for money going in, positive for money coming out/the final value.
    Newton's method, falling back to bisection when it doesn't converge. None if
    there's no sign change (so no rate makes the flows balance) or fewer than 2 flows."""
    if len(flows) < 2:
        return None
    flows = sorted(flows, key=lambda f: f[0])
    t0 = flows[0][0]
    if not any(cf < 0 for _, cf in flows) or not any(cf > 0 for _, cf in flows):
        return None

    def npv(rate: float) -> float:
        return sum(cf / (1 + rate) ** ((d - t0).days / 365) for d, cf in flows)

    def dnpv(rate: float) -> float:
        return sum(-cf * ((d - t0).days / 365) / (1 + rate) ** (((d - t0).days / 365) + 1) for d, cf in flows)

    rate = guess
    for _ in range(100):
        try:
            value, deriv = npv(rate), dnpv(rate)
        except (OverflowError, ZeroDivisionError):
            break
        if abs(deriv) < 1e-12:
            break
        new_rate = rate - value / deriv
        if new_rate <= -0.999:
            new_rate = (rate - 0.999) / 2  # keep (1+r) positive; nudge toward -1 instead of past it
        if abs(new_rate - rate) < 1e-9:
            return new_rate
        rate = new_rate
    else:
        if abs(npv(rate)) < 1e-6:
            return rate

    # Bisection fallback: only works if the sign actually changes in this range.
    lo, hi = -0.99, 10.0
    try:
        f_lo, f_hi = npv(lo), npv(hi)
    except (OverflowError, ZeroDivisionError):
        return None
    if f_lo * f_hi > 0:
        return None
    for _ in range(200):
        mid = (lo + hi) / 2
        f_mid = npv(mid)
        if abs(f_mid) < 1e-6:
            return mid
        if f_lo * f_mid < 0:
            hi = mid
        else:
            lo, f_lo = mid, f_mid
    return (lo + hi) / 2


def _deposit_flows(conn, bucket: str, start: str | None = None, end: str | None = None) -> list[tuple[date, int]]:
    """Cash flows (agorot): each approved month's allocation into `bucket` is negative
    (money in) and each withdrawal from it positive (money out), dated by when it was actually approved (falling back to the session month's
    first day if that's somehow missing)."""
    rows = conn.execute(
        "SELECT m.amount, s.month, s.approved_at FROM ("
        "SELECT session_id, bucket, amount FROM allocations WHERE amount > 0 "
        "UNION ALL SELECT session_id, bucket, -amount FROM withdrawals"
        ") m JOIN sessions s ON s.id = m.session_id "
        "WHERE m.bucket = ? AND s.status = 'approved' ORDER BY s.month", (bucket,),
    ).fetchall()
    dated = [(date.fromisoformat((r["approved_at"] or f"{r['month']}-01")[:10]), -r["amount"]) for r in rows]
    # History starts with the first deposit ever, not the window's: earlier withdrawals
    # came out of money we never saw go in.
    first = min((d for d, cf in dated if cf < 0), default=None)
    out = []
    for d, cf in sorted(dated):
        if not first or d < first:
            continue
        if start and d < date.fromisoformat(start):
            continue
        if end and d > date.fromisoformat(end):
            continue
        out.append((d, cf))
    return out


def _bucket_ids(conn, bucket: str) -> set[int]:
    from . import portfolio as pm
    return {acc["id"] for acc in conn.execute("SELECT * FROM accounts WHERE active = 1") if pm.group_of(acc) == bucket}


def _bucket_value_at(conn, bucket: str, on_date: str) -> int | None:
    """Entered balances of this bucket's accounts as of `on_date`. A reasonable
    approximation for a past date: unlike today's live estimate, it doesn't re-run
    daily prices for that day. None if nothing was entered that early."""
    return history.value_at(history.timeline(conn, _bucket_ids(conn, bucket), entered_only=True), on_date)


def _bucket_value_today(conn, bucket: str) -> int:
    from . import portfolio as pm
    values = estimates.current_values(conn)
    return sum(values.get(acc["id"], (0, False))[0]
               for acc in conn.execute("SELECT * FROM accounts WHERE active = 1") if pm.group_of(acc) == bucket)


def _benchmark_series(conn) -> list[tuple[str, float]] | None:
    """(date, ILS price) for the benchmark, converted at that day's BoI rate."""
    rows = conn.execute(
        "SELECT date, value, currency FROM market_data WHERE source = 'yahoo' AND symbol = ? AND kind = 'price' "
        "ORDER BY date", (BENCHMARK_SYMBOL,),
    ).fetchall()
    if not rows:
        return None
    # One query per currency, not one per day: estimates.fx_rate's rule, the last rate on or before
    # the date, else the earliest.
    fx: dict[str, tuple[list[str], list[float]]] = {}
    out = []
    for r in rows:
        currency = estimates.in_major_units(r["currency"] or "USD", 0)[0]
        if currency in ("ILS", ""):
            rate = 1.0
        else:
            if currency not in fx:
                found = conn.execute("SELECT date, rate FROM fx WHERE currency = ? ORDER BY date", (currency,)).fetchall()
                fx[currency] = ([f["date"] for f in found], [f["rate"] for f in found])
            dates, rates = fx[currency]
            rate = rates[max(bisect_right(dates, r["date"]) - 1, 0)] if dates else None
        if rate:
            out.append((r["date"], r["value"] * rate))
    return out or None


def _benchmark_price_on_or_before(series: list[tuple[str, float]], on_date: str) -> float | None:
    i = bisect_right(series, on_date, key=itemgetter(0))
    return series[i - 1][1] if i else None


def _benchmark_equivalent_value(benchmark_series, flows_in: list[tuple[date, int]], as_of_price: float) -> int | None:
    """If every amount in `flows_in` (date, agorot invested - always positive) had
    bought the benchmark at its price on that date instead, what's it worth at
    `as_of_price`? None if any date is missing a benchmark price to buy in at."""
    units = 0.0
    for d, amount in flows_in:
        price = _benchmark_price_on_or_before(benchmark_series, d.isoformat())
        if not price:
            return None
        units += amount / price
    return round(units * as_of_price)


def _windowed_return(conn, bucket: str, start: str, end: str, benchmark_series) -> dict:
    """Money-weighted return for `bucket` between start and end (ours, and what the
    same deposits would have returned in the benchmark). A notional "starting
    value" deposit and an "ending value" withdrawal bracket the window, so a
    12-month or calendar-year slice is measured on its own, not since the beginning."""
    deposits = _deposit_flows(conn, bucket, start, end)
    start_value = _bucket_value_at(conn, bucket, start)
    end_value = _bucket_value_today(conn, bucket) if end >= date.today().isoformat() else _bucket_value_at(conn, bucket, end)
    flows = list(deposits)
    if start_value:
        flows.append((date.fromisoformat(start), -start_value))
    if end_value:
        flows.append((date.fromisoformat(end), end_value))
    ours = xirr(flows)

    bench = None
    if benchmark_series:
        end_price = _benchmark_price_on_or_before(benchmark_series, end)
        flows_in = [(d, -cf) for d, cf in deposits]
        if start_value:
            flows_in.append((date.fromisoformat(start), start_value))
        if end_price and flows_in:
            bench_end_value = _benchmark_equivalent_value(benchmark_series, flows_in, end_price)
            if bench_end_value:
                bench_flows = [(d, cf) for d, cf in deposits]
                if start_value:
                    bench_flows.append((date.fromisoformat(start), -start_value))
                bench_flows.append((date.fromisoformat(end), bench_end_value))
                bench = xirr(bench_flows)
    return {"ours": ours, "benchmark": bench}


def value_vs_benchmark_points(conn, bucket: str) -> dict | None:
    """Ours and the S&P 500 equivalent on each day the bucket's value is known, plus
    today. Both hold the same money at the same dates: what was there when the first
    deposit was made, then every deposit. None if there's nothing to plot."""
    deposits = _deposit_flows(conn, bucket)
    bench_series = _benchmark_series(conn)
    if not deposits or not bench_series:
        return None
    start, today_s = deposits[0][0].isoformat(), date.today().isoformat()
    flows_in = [(d, -cf) for d, cf in deposits]
    start_value = _bucket_value_at(conn, bucket, start)
    if start_value:
        flows_in.append((date.fromisoformat(start), start_value))
    known = [p for p in history.timeline(conn, _bucket_ids(conn, bucket)) if start <= p[0] < today_s]
    ours = history.thin(known + [(today_s, _bucket_value_today(conn, bucket))])
    bench = []
    for d, _ in ours:
        price = _benchmark_price_on_or_before(bench_series, d)
        value = price and _benchmark_equivalent_value(
            bench_series, [f for f in flows_in if f[0].isoformat() <= d], price)
        if value is None:
            return None
        bench.append((d, value))
    return {"Ours": ours, "S&P 500": bench}


def bucket_returns(conn, bucket: str, today: date | None = None) -> dict:
    """Since-start, last-12-months and per-calendar-year returns for one investable
    bucket (emergency/short-term/long-term/IRA), ours and the S&P 500 benchmark."""
    today = today or date.today()
    today_s = today.isoformat()
    deposits = _deposit_flows(conn, bucket)
    if not deposits or (today - deposits[0][0]).days / 30.4 < MIN_MONTHS_HISTORY:
        return {"enough_history": False}

    bench_series = _benchmark_series(conn)
    since_start = _windowed_return(conn, bucket, deposits[0][0].isoformat(), today_s, bench_series)
    last_12 = _windowed_return(conn, bucket, (today - timedelta(days=365)).isoformat(), today_s, bench_series)
    years = {}
    for year in range(deposits[0][0].year, today.year + 1):
        start = f"{year}-01-01"
        end = f"{year}-12-31" if year < today.year else today_s
        years[year] = _windowed_return(conn, bucket, start, end, bench_series)
    return {"enough_history": True, "since_start": since_start, "last_12_months": last_12, "years": years}


def fund_return(conn, bucket: str) -> dict:
    """Pension/Hishtalmut: the fund's own published return, not a money-weighted
    figure of ours (there's no logged contribution history to measure against -
    deposits are payroll-automatic)."""
    since_start = projection.bucket_annual_yield(conn, bucket)
    rows = []
    for acc in conn.execute("SELECT * FROM accounts WHERE active = 1 AND bucket = ?", (bucket,)):
        if acc["price_source"] in ("gemelnet", "pensianet") and acc["symbol"]:
            rows += conn.execute(
                "SELECT value FROM market_data WHERE source = ? AND symbol = ? AND kind = 'monthly_return' "
                "ORDER BY date DESC LIMIT 12", (acc["price_source"], acc["symbol"]),
            ).fetchall()
    last_12 = None
    if len(rows) >= MIN_MONTHS_HISTORY:
        last_12 = estimates.compound(rows) ** (12 / len(rows)) - 1
    return {"enough_history": since_start is not None, "since_start": since_start, "last_12_months": last_12}
