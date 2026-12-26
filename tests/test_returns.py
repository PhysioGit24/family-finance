"""Our real money-weighted return per portfolio, vs. the S&P 500 benchmark."""
from datetime import date

import pytest

from app import logic, planner, returns


def add_account(conn, name, bucket, **kw):
    cols = {"name": name, "bucket": bucket, **kw}
    conn.execute(f"INSERT INTO accounts ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", list(cols.values()))
    conn.commit()
    return conn.execute("SELECT id FROM accounts WHERE name = ?", (name,)).fetchone()["id"]


def enter(conn, acc_id, balance, on):
    s = logic.get_or_create_session(conn, on[:7])
    logic.save_balances(conn, s, {acc_id: balance}, "A", on_date=on)


def add_approved_allocation(conn, month, bucket, amount, approved_at):
    """Bypasses the full session-approval flow for test setup speed - inserts as
    'draft' first (the allocations_locked_ins trigger blocks inserting straight
    into an already-approved session), then flips it to approved."""
    conn.execute("INSERT INTO sessions (month, savings_amount, status, created_at) VALUES (?, ?, 'draft', 'x')",
                 (month, amount))
    sid = conn.execute("SELECT id FROM sessions WHERE month = ?", (month,)).fetchone()["id"]
    conn.execute("INSERT INTO allocations (session_id, bucket, amount) VALUES (?, ?, ?)", (sid, bucket, amount))
    conn.execute("UPDATE sessions SET status = 'approved', approved_at = ? WHERE id = ?", (approved_at, sid))
    conn.commit()
    return sid


# ---- xirr (pure) -----------------------------------------------------------------

def test_xirr_matches_hand_checked_value():
    flows = [(date(2025, 1, 1), -1000_00), (date(2026, 1, 1), 1100_00)]
    assert returns.xirr(flows) == pytest.approx(0.10, abs=1e-4)


def test_xirr_two_deposits_known_case():
    # 1000 now, 1000 in 6 months, worth 2200 a year after the first deposit.
    flows = [(date(2025, 1, 1), -1000_00), (date(2025, 7, 1), -1000_00), (date(2026, 1, 1), 2200_00)]
    r = returns.xirr(flows)
    # Verify by plugging the rate back into the NPV formula, not a second implementation.
    npv = sum(cf / (1 + r) ** ((d - date(2025, 1, 1)).days / 365) for d, cf in flows)
    assert abs(npv) < 1  # agorot-level precision


def test_xirr_needs_at_least_two_flows():
    assert returns.xirr([]) is None
    assert returns.xirr([(date(2025, 1, 1), -1000_00)]) is None


def test_xirr_needs_both_a_deposit_and_a_return():
    assert returns.xirr([(date(2025, 1, 1), -1000_00), (date(2026, 1, 1), -100_00)]) is None
    assert returns.xirr([(date(2025, 1, 1), 1000_00), (date(2026, 1, 1), 100_00)]) is None


def test_xirr_single_deposit_total_loss():
    flows = [(date(2025, 1, 1), -1000_00), (date(2026, 1, 1), 500_00)]
    assert returns.xirr(flows) == pytest.approx(-0.5, abs=1e-4)


# ---- bucket_returns: no history, and with a benchmark affected by FX -----------

def test_bucket_returns_not_enough_history(conn):
    assert returns.bucket_returns(conn, "long_term", today=date(2026, 1, 1)) == {"enough_history": False}


def test_bucket_returns_with_benchmark_fx(conn):
    add_approved_allocation(conn, "2025-01", "long_term", 10_000_00, "2025-01-01T00:00:00")
    acc = add_account(conn, "LT fund", "long_term")
    enter(conn, acc, 11_000_00, "2026-01-01")  # we made 10% in shekels

    # SPY up 10% in USD; the shekel weakened from 3.50 to 4.00 over the same year.
    conn.executemany("INSERT INTO market_data VALUES ('yahoo', 'SPY', ?, 'price', ?, 'USD', 'x')",
                     [("2025-01-01", 400.0), ("2026-01-01", 440.0)])
    conn.executemany("INSERT INTO fx VALUES (?, 'USD', ?)", [("2025-01-01", 3.50), ("2026-01-01", 4.00)])

    result = returns.bucket_returns(conn, "long_term", today=date(2026, 1, 1))
    assert result["enough_history"] is True
    assert result["since_start"]["ours"] == pytest.approx(0.10, abs=1e-3)
    # S&P 500 in shekels: 1.10 (USD gain) * (4.00/3.50) (FX) - 1 = 0.25714...
    assert result["since_start"]["benchmark"] == pytest.approx(0.257143, abs=1e-3)
    assert result["last_12_months"]["ours"] == pytest.approx(0.10, abs=1e-3)


def test_value_vs_benchmark_points(conn):
    add_approved_allocation(conn, "2025-01", "long_term", 10_000_00, "2025-01-01T00:00:00")
    acc = add_account(conn, "LT fund", "long_term")
    enter(conn, acc, 11_000_00, "2026-01-01")
    conn.executemany("INSERT INTO market_data VALUES ('yahoo', 'SPY', ?, 'price', ?, 'USD', 'x')",
                     [("2025-01-01", 400.0), ("2026-01-01", 440.0)])
    conn.executemany("INSERT INTO fx VALUES (?, 'USD', ?)", [("2025-01-01", 3.50), ("2026-01-01", 4.00)])
    points = returns.value_vs_benchmark_points(conn, "long_term")
    assert points["Ours"][-1][1] == 11_000_00
    assert points["S&P 500"][-1][1] == pytest.approx(round(10_000_00 * 1.1 * (4.00 / 3.50)), abs=2)


# ---- fund_return: Pension/Hishtalmut use the published fund return, not XIRR ---

def test_fund_return_uses_published_gemelnet_returns(conn):
    acc = add_account(conn, "Pension fund", "pension", price_source="gemelnet", symbol="77")
    enter(conn, acc, 100_00, "2024-01-01")
    conn.executemany("INSERT INTO market_data VALUES ('gemelnet', '77', ?, 'monthly_return', ?, '', 'x')",
                     [(f"2025-{m:02d}", 1.0) for m in range(1, 13)])
    r = returns.fund_return(conn, "pension")
    assert r["enough_history"] is True and r["since_start"] is not None and r["last_12_months"] is not None


def test_fund_return_not_enough_history(conn):
    add_account(conn, "No fund", "hishtalmut")
    r = returns.fund_return(conn, "hishtalmut")
    assert r["enough_history"] is False


# ---- route ------------------------------------------------------------------------

def test_returns_page_renders(client):
    page = client.get("/returns").text
    assert "Not enough history yet" in page and "Pension" in page



def test_withdrawal_lowers_net_inflow_and_recent_average(conn):
    add_approved_allocation(conn, "2025-01", "long_term", 10_000_00, "2025-01-01T00:00:00")
    add_approved_allocation(conn, "2025-02", "long_term", 2_000_00, "2025-02-01T00:00:00")
    inflow = -sum(cf for _, cf in returns._deposit_flows(conn, "long_term"))
    pace = planner.recent_monthly(conn, "long_term")
    # A locked month can't be reopened, so the same month is built again with the withdrawal.
    conn.execute("INSERT INTO sessions (month, savings_amount, status, created_at) VALUES ('2025-03', 0, 'draft', 'x')")
    new = conn.execute("SELECT id FROM sessions WHERE month = '2025-03'").fetchone()["id"]
    conn.execute("INSERT INTO withdrawals (session_id, bucket, amount, created_at) VALUES (?, 'long_term', ?, 'x')",
                 (new, 3_000_00))
    conn.execute("UPDATE sessions SET status = 'approved', approved_at = '2025-03-01T00:00:00' WHERE id = ?", (new,))
    assert -sum(cf for _, cf in returns._deposit_flows(conn, "long_term")) == inflow - 3_000_00
    assert planner.recent_monthly(conn, "long_term") == (10_000_00 + 2_000_00 - 3_000_00) // 3 < pace


def test_window_keeps_withdrawals_before_its_first_deposit(conn):
    add_approved_allocation(conn, "2025-01", "long_term", 10_000_00, "2025-01-01T00:00:00")
    conn.execute("INSERT INTO sessions (month, savings_amount, status, created_at) VALUES ('2026-01', 0, 'draft', 'x')")
    sid = conn.execute("SELECT id FROM sessions WHERE month = '2026-01'").fetchone()["id"]
    conn.execute("INSERT INTO withdrawals (session_id, bucket, amount, created_at) VALUES (?, 'long_term', ?, 'x')",
                 (sid, 3_000_00))
    conn.execute("UPDATE sessions SET status = 'approved', approved_at = '2026-01-10T00:00:00' WHERE id = ?", (sid,))
    add_approved_allocation(conn, "2026-06", "long_term", 1_000_00, "2026-06-01T00:00:00")
    assert returns._deposit_flows(conn, "long_term", "2026-01-01", "2026-12-31") == [
        (date(2026, 1, 10), 3_000_00), (date(2026, 6, 1), -1_000_00)]


def test_benchmark_lookups_do_not_grow_with_the_price_history(conn):
    add_approved_allocation(conn, "2025-01", "long_term", 10_000_00, "2025-01-01T00:00:00")
    acc = add_account(conn, "LT fund", "long_term")
    enter(conn, acc, 11_000_00, "2026-01-01")
    conn.executemany("INSERT INTO market_data VALUES ('yahoo', 'SPY', ?, 'price', 400, 'USD', 'x')",
                     [(f"2025-{m:02d}-{d:02d}",) for m in range(1, 13) for d in range(1, 29)])
    conn.executemany("INSERT INTO fx VALUES (?, 'USD', ?)", [("2025-06-01", 3.50), ("2025-09-01", 4.00)])
    # a date before the first rate takes the earliest one, later ones the last rate on or before
    series = returns._benchmark_series(conn)
    assert [returns._benchmark_price_on_or_before(series, d) for d in ("2024-12-31", "2025-01-01", "2025-08-31", "2025-09-02")] \
        == [None, 1400.0, 1400.0, 1600.0]
    queries = []
    conn.set_trace_callback(queries.append)
    returns._benchmark_series(conn)
    assert len(queries) <= 3
