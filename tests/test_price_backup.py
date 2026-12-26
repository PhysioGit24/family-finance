"""Yahoo as Maya's backup, and refusing prices in the wrong unit."""
import json
from datetime import date, datetime, timedelta, timezone

import pytest

from app import db, estimates, funds_list, gains, jobs, lookup, sources, tax

TODAY = date.today()
DAY = TODAY.isoformat()


def ago(days):
    return (TODAY - timedelta(days=days)).isoformat()


def fail(*a):
    raise sources.SourceError("down")


def chart(currency, close):
    stamp = int(datetime(TODAY.year, TODAY.month, TODAY.day, 7, tzinfo=timezone.utc).timestamp())
    return {"chart": {"result": [{"meta": {"currency": currency}, "timestamp": [stamp],
                                  "indicators": {"quote": [{"close": [close]}]}}]}}


def store(conn, day, value, currency="ILS"):
    lookup.cache_rows(conn, "maya", "111", "price", currency, [(day, value)])


def prices(conn):
    return [tuple(r) for r in conn.execute("SELECT date, value, currency FROM market_data WHERE symbol = '111' ORDER BY date")]


def error(conn):
    return conn.execute("SELECT last_error FROM source_status WHERE source = 'maya 111'").fetchone()[0]


@pytest.fixture
def maya_down(conn, monkeypatch):
    conn.execute("INSERT INTO accounts (name, bucket, price_source, symbol) "
                 "VALUES ('F', 'long', 'maya', '111')")
    monkeypatch.setattr(sources, "fetch_maya", fail)
    monkeypatch.setattr(sources, "fetch_price", fail)  # the S&P 500 benchmark
    monkeypatch.setenv("FD_TWELVEDATA_KEY", "k")
    monkeypatch.setattr(sources, "fetch_price_twelvedata", lambda s: pytest.fail("Yahoo only"))
    return conn


def listed(conn, symbol="IN.FF1"):
    funds_list.refresh(conn, sources.parse_tase_list([{"Id": 111, "Name": "a", "Smb": "אנ.סז1", "Type": 1, "SubTypeDesc": "קרן סל"}],
                                                     [{"Id": 111, "Name": "a", "Smb": symbol}]))


def yahoo(monkeypatch, currency, close):
    asked = []
    monkeypatch.setattr(sources, "_get_json", lambda url, *a: asked.append(url) or chart(currency, close))
    return asked


@pytest.mark.parametrize("currency, close", [("ILA", 1234.0), ("ILS", 12.34)])
def test_maya_down_gives_yahoo_price_in_ils(maya_down, monkeypatch, currency, close):
    listed(maya_down)
    asked = yahoo(monkeypatch, currency, close)
    jobs.update_accounts(maya_down)
    assert prices(maya_down) == [(DAY, 12.34, "ILS")]
    assert error(maya_down) is None
    assert len(asked) == 1 and "/IN-FF1.TA?" in asked[0] and "interval=1d" in asked[0]


def test_other_currency_is_refused(maya_down, monkeypatch):
    listed(maya_down)
    store(maya_down, ago(1), 12.0)
    yahoo(monkeypatch, "USD", 12.0)
    jobs.update_accounts(maya_down)
    assert prices(maya_down) == [(ago(1), 12.0, "ILS")]
    assert "not ILA or ILS" in error(maya_down)


@pytest.mark.parametrize("symbol", ["", "IN.FF1"])
def test_no_ticker_or_yahoo_down_keeps_last_price(maya_down, monkeypatch, symbol):
    listed(maya_down, symbol)
    store(maya_down, ago(1), 12.0)
    asked = []
    monkeypatch.setattr(sources, "_get_json", lambda url, *a: asked.append(url) or fail())
    jobs.update_accounts(maya_down)
    assert prices(maya_down) == [(ago(1), 12.0, "ILS")]
    assert error(maya_down).startswith("down")
    assert bool(asked) == bool(symbol)


@pytest.mark.parametrize("stored_day", [0, 10])
@pytest.mark.parametrize("factor", [100, 0.01])
def test_100x_series_is_refused(conn, stored_day, factor):
    store(conn, ago(stored_day), 12.0)
    with pytest.raises(sources.SourceError):
        store(conn, DAY, 12.1 * factor)
    assert prices(conn) == [(ago(stored_day), 12.0, "ILS")]


def test_100x_new_day_beside_matching_overlap_is_refused(conn):
    store(conn, ago(1), 12.0)
    with pytest.raises(sources.SourceError):
        lookup.cache_rows(conn, "maya", "111", "price", "ILS", [(ago(1), 12.0), (DAY, 1200.0)])
    assert prices(conn) == [(ago(1), 12.0, "ILS")]


@pytest.mark.parametrize("day, value, currency", [(DAY, 1.2, "ILS"), (DAY, 120.0, "ILS"), (DAY, 1200.0, "ILA")])
def test_split_and_relabelled_unit_are_accepted(conn, day, value, currency):
    store(conn, DAY, 12.0)
    store(conn, day, value, currency)
    assert prices(conn) == [(DAY, value, currency)]


def test_older_than_the_window_is_not_compared(conn):
    store(conn, DAY, 1200.0)
    store(conn, ago(11), 12.0)
    assert len(prices(conn)) == 2


def test_job_records_the_refusal_and_keeps_old_prices(maya_down, monkeypatch):
    store(maya_down, ago(1), 12.0)
    monkeypatch.setattr(sources, "fetch_maya", lambda s: ("ILS", [(DAY, 1200.0)]))
    jobs.update_accounts(maya_down)
    assert prices(maya_down) == [(ago(1), 12.0, "ILS")]
    assert "units mixed up" in error(maya_down)


def test_start_price_refusal_does_not_stop_the_job(conn, monkeypatch):
    conn.execute("INSERT INTO accounts (name, bucket, price_source, symbol) "
                 "VALUES ('F', 'long', 'maya', '111')")
    store(conn, DAY, 12.0)
    monkeypatch.setattr(jobs.logic, "latest_balances",
                        lambda c: {r["id"]: {"id": 1, "balance": 5, "date": ago(1)} for r in c.execute("SELECT id FROM accounts")})
    monkeypatch.setattr(sources, "fetch_price_on", lambda *a: ("ILS", 1200.0))
    jobs.fill_start_prices(conn)
    assert prices(conn) == [(DAY, 12.0, "ILS")]


def test_costs_worked_out_from_the_100x_prices_are_corrected_once(conn):
    conn.execute("DELETE FROM settings WHERE key LIKE 'maya_%'")  # as on an install from before
    conn.execute("INSERT INTO users (id, name, created_at) VALUES (1, 'Alex', 'x')")
    # 1,000 units at a real 1.50, stored as 150. Costs: all from the wrong price; 200 units ticked for 300 ILS
    # of real money; a real one from a broker file. A gaining ETF pays the tax the false loss would cancel.
    funds = [(1, "5100001", 1000, 15_000_000), (2, "5100002", 1000, 800 * 15_000 + 30_000), (3, "5100003", 1000, 140_000),
             (4, "1159250", 100, 5_000_000)]
    for acc, symbol, shares, basis in funds:
        conn.execute("INSERT INTO accounts (id, name, bucket, price_source, symbol, shares, tracked_units, tracked_basis, "
                     "tracked_since, invested_date, tax_method) VALUES (?, 'Fund', 'long_term', 'maya', ?, ?, ?, ?, "
                     "'2026-06-01', '2026-06-01', 'ils_cpi')", (acc, symbol, shares, shares, basis))
        lookup.cache_rows(conn, "maya", symbol, "price", "ILS", [(DAY, 700.0 if acc == 4 else 150.0)])
        conn.execute("INSERT INTO snapshots (id, account_id, date, balance, kind, created_at) "
                     "VALUES (?, ?, '2026-06-01', ?, 'entered', 'x')", (acc, acc, 7_000_000 if acc == 4 else 15_000_000))
    conn.execute("INSERT INTO sessions (id, month, created_at) VALUES (1, '2026-06', 'x')")
    conn.execute("INSERT INTO transfers (session_id, description, amount, done, applied) VALUES (1, 'Buy', 29000, 1, ?)",
                 (json.dumps({"account_id": 2, "shares": 200, "invested": 30_000}),))
    conn.commit()
    db.init(conn)
    basis = lambda: [r[0] for r in conn.execute("SELECT tracked_basis FROM accounts ORDER BY id")]
    assert basis() == [150_000, 150_000, 140_000, 5_000_000]
    values = estimates.current_values(conn)
    fund = conn.execute("SELECT * FROM accounts WHERE id = 1").fetchone()
    assert gains.of(values[1][0], fund)["pct"] == 0
    with_funds = tax.portfolio_tax(conn, values=values)["total_tax"]
    conn.execute("UPDATE accounts SET active = 0 WHERE id IN (1, 2, 3)")
    # Only the real cost's own gain (100 ILS) adds to the ETF's tax; no false loss takes any away.
    assert with_funds >= tax.portfolio_tax(conn, values=values)["total_tax"] > 0
    db.init(conn)
    assert basis() == [150_000, 150_000, 140_000, 5_000_000]


@pytest.mark.parametrize("shares, ticked, paid, basis, right", [
    (1000, 950, 142_500, 892_500, 150_000),  # 50 units typed by hand at 100x, the rest really bought
    (5, 10, 1_500, 750, 750),  # ticked units partly removed since: the cost is right
    (5, 10, 1_500, 751_500, 9_000),  # the same, with units typed at 100x: still over 10 times the whole worth
])
def test_only_the_cost_of_units_not_ticked_is_corrected(conn, shares, ticked, paid, basis, right):
    conn.execute("DELETE FROM settings WHERE key LIKE 'maya_%'")
    conn.execute("INSERT INTO accounts (id, name, bucket, price_source, symbol, shares, tracked_basis) "
                 "VALUES (1, 'Fund', 'long_term', 'maya', '5100001', ?, ?)", (shares, basis))
    lookup.cache_rows(conn, "maya", "5100001", "price", "ILS", [(DAY, 150.0)])
    conn.execute("INSERT INTO sessions (id, month, created_at) VALUES (1, '2026-06', 'x')")
    conn.execute("INSERT INTO transfers (session_id, description, amount, done, applied) VALUES (1, 'Buy', ?, 1, ?)",
                 (paid, json.dumps({"account_id": 1, "shares": ticked, "invested": paid})))
    conn.commit()
    db.init(conn)
    assert conn.execute("SELECT tracked_basis FROM accounts").fetchone()[0] == right


def test_a_database_with_its_prices_already_divided_still_gets_the_costs_corrected(conn):
    conn.execute("DELETE FROM settings WHERE key = 'maya_costs_rescaled'")  # maya_funds_rescaled stays set
    conn.execute("INSERT INTO accounts (id, name, bucket, price_source, symbol, shares, tracked_basis) "
                 "VALUES (1, 'Fund', 'long_term', 'maya', '5100001', 1000, 15000000)")
    lookup.cache_rows(conn, "maya", "5100001", "price", "ILS", [(DAY, 1.5)])
    conn.commit()
    db.init(conn)
    db.init(conn)
    assert conn.execute("SELECT tracked_basis FROM accounts").fetchone()[0] == 150_000
    assert conn.execute("SELECT value FROM market_data").fetchone()[0] == 1.5  # not divided again


def test_fund_prices_stored_in_agorot_are_divided_once(conn):
    conn.execute("DELETE FROM settings WHERE key LIKE 'maya_%'")  # as on an install from before
    conn.executemany("INSERT INTO fund_list VALUES (?, '', '', '', ?, '', '', '')",
                     [("5100001", "fund"), ("5200002", "stock")])
    old = {"5100001": 226.0, "5300003": 150.0, "5200002": 40.0, "1183441": 2.5}
    for symbol, value in old.items():
        lookup.cache_rows(conn, "maya", symbol, "price", "ILS", [(ago(1), value)])
    db.init(conn)
    db.init(conn)
    stored = dict(conn.execute("SELECT symbol, value FROM market_data").fetchall())
    assert stored == {"5100001": 2.26, "5300003": 1.5, "5200002": 40.0, "1183441": 2.5}
    lookup.cache_rows(conn, "maya", "5100001", "price", "ILS", [(DAY, 2.28)])
