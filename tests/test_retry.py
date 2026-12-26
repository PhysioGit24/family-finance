"""The hourly updater: one full run a day, then only what failed."""
from datetime import date, timedelta

import pytest

from app import alerts, db, funds_list, jobs, sources, track_list


@pytest.fixture
def net(conn, monkeypatch):
    """Every fetch is faked and noted in `calls`; names in `down` fail. `time` is the job's clock."""
    class Net:
        calls, down, time, price = [], set(), "2026-10-20T01:00:00+00:00", 10.0

    def fake(name, value):
        def fetch(*args):
            key = args[0] if args else name
            Net.calls.append(key)
            if key in Net.down:
                raise sources.SourceError("down")
            return value()
        return fetch

    monkeypatch.setattr(jobs, "now", lambda: Net.time)
    monkeypatch.setattr(sources, "fetch_fx", fake("fx", lambda: []))
    monkeypatch.setattr(sources, "fetch_cbs_cpi", fake("cpi", lambda: []))
    monkeypatch.setattr(sources, "fetch_price", fake("price", lambda: ("ILS", [("2026-10-19", Net.price)])))
    monkeypatch.setattr(sources, "fetch_tase_list", fake("list", lambda: [
        {"number": "1", "name_he": "a", "name_en": "a", "symbol": "", "kind": "fund"}]))
    monkeypatch.setattr(funds_list, "refresh_fees", lambda c: Net.calls.append("fees"))
    monkeypatch.setattr(track_list, "due", lambda c, s: False)
    monkeypatch.setattr(sources, "_fetch", lambda url, *a: pytest.fail(f"real request: {url}"))
    for symbol in ("AAA", "BBB"):
        conn.execute("INSERT INTO accounts (name, bucket, price_source, symbol) VALUES (?, 'long', 'yahoo', ?)", ("Fund " + symbol, symbol))
    conn.commit()
    return Net


def test_later_run_fetches_only_what_failed(conn, net):
    net.down = {"BBB", "cpi"}
    jobs.daily(conn)
    assert {"fx", "cpi", "AAA", "BBB", "SPY", "list", "fees"} <= set(net.calls)
    net.calls.clear()
    jobs.daily(conn)
    assert sorted(net.calls) == ["BBB", "cpi"]


def test_nothing_is_requested_or_redone_when_all_succeeded(conn, net, monkeypatch):
    jobs.daily(conn)
    net.calls.clear()
    monkeypatch.setattr(jobs, "_apply", lambda *a: pytest.fail("nothing new"))
    jobs.daily(conn)
    assert net.calls == []


def test_nothing_new_leaves_alerts_alone(conn, net, monkeypatch):
    net.down = {"BBB"}
    jobs.daily(conn)
    monkeypatch.setattr(jobs, "_apply", lambda *a: pytest.fail("nothing new"))
    jobs.daily(conn)


def test_crashed_full_run_is_repeated_in_full(conn, net, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(jobs, "fill_start_prices", lambda c: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            jobs.daily(conn)
    net.calls.clear()
    jobs.daily(conn)
    assert {"fx", "AAA", "fees"} <= set(net.calls)


def test_next_day_and_forced_runs_are_full(conn, net):
    jobs.daily(conn)
    for full, time in ((True, net.time), (False, "2026-10-21T05:00:00+00:00")):
        net.calls.clear()
        net.time = time
        jobs.daily(conn, full)
        assert {"fx", "AAA", "fees"} <= set(net.calls)


def test_retry_adds_no_second_estimate_the_same_day(conn, net):
    conn.execute("INSERT INTO snapshots (account_id, date, balance, kind, created_at) VALUES (1, '2026-10-01', 1000, 'entered', 'x')")
    conn.execute("INSERT INTO market_data VALUES ('yahoo', 'AAA', '2026-10-01', 'price', 8.0, 'ILS', 'x')")
    conn.commit()
    net.down = {"BBB"}
    jobs.daily(conn)
    net.down, net.price = set(), 12.0
    jobs.daily(conn)
    assert conn.execute("SELECT COUNT(*) FROM snapshots WHERE kind = 'estimated'").fetchone()[0] == 1


def test_reopened_move_alert_is_not_pushed_twice(conn, monkeypatch):
    today, key = date.today(), "move:1:x"
    for found in ({key: ("anomaly", "m")}, {}, {key: ("anomaly", "m")}):
        monkeypatch.setattr(alerts, "evaluate", lambda *a, f=found: f)
        alerts.refresh(conn, today)
        with db.transaction(conn):
            conn.execute("UPDATE alerts SET notified = 1 WHERE resolved_at IS NULL")
    assert conn.execute("SELECT notified, resolved_at FROM alerts").fetchone()[:] == (1, None)


@pytest.mark.parametrize("phone", [False, True])
def test_a_fund_saved_by_units_during_an_outage_gets_its_balance(conn, net, monkeypatch, phone):
    if phone:
        monkeypatch.setenv("FD_LOCAL", "1")
        monkeypatch.setenv("FD_PRICES", "1")
    monkeypatch.setattr(sources, "fetch_price", lambda s: ("USD", [("2026-10-19", 10.0)]))
    monkeypatch.setattr(sources, "fetch_fx", lambda: [("2026-10-19", "USD", 3.5)])
    conn.execute("UPDATE accounts SET shares = 2 WHERE symbol = 'AAA'")
    conn.execute("UPDATE accounts SET shares = 0 WHERE symbol = 'BBB'")  # sold
    for name in ("Has a balance", "Has holdings"):
        conn.execute("INSERT INTO accounts (name, bucket, price_source, symbol, shares) VALUES (?, 'long', 'yahoo', 'AAA', 5)", (name,))
    conn.execute("INSERT INTO snapshots (account_id, date, balance, kind, created_at) "
                 "SELECT id, '2026-10-01', 1000, 'entered', 'x' FROM accounts WHERE name = 'Has a balance'")
    conn.execute("INSERT INTO holdings (account_id, name) SELECT id, 'h' FROM accounts WHERE name = 'Has holdings'")
    conn.commit()
    jobs.daily(conn)
    typed = [tuple(r) for r in conn.execute("SELECT a.name, s.balance FROM snapshots s JOIN accounts a ON a.id = s.account_id "
                                            "WHERE s.kind = 'entered' ORDER BY s.balance")]
    assert typed == [("Has a balance", 1000), ("Fund AAA", 2 * 10 * 350)]
    assert conn.execute("SELECT currency FROM accounts WHERE name = 'Fund AAA'").fetchone()[0] == "USD"


def test_a_run_before_five_is_full_only_when_a_day_was_missed(conn, net, monkeypatch):
    pushed = []
    monkeypatch.setattr(alerts, "notify", lambda c: pushed.append(net.time[:10]))
    jobs.daily(conn)  # 20 Oct 01:00, a new install
    assert pushed == ["2026-10-20"]
    net.calls.clear()
    net.time = "2026-10-21T04:30:00+00:00"
    jobs.daily(conn)
    assert net.calls == []
    net.time = "2026-10-22T04:30:00+00:00"
    jobs.daily(conn)
    assert {"fx", "AAA", "fees"} <= set(net.calls) and pushed == ["2026-10-20"]  # fetched, but nobody is woken
    assert db.get_setting(conn, "full_run_day") == "2026-10-22"
    net.time = "2026-10-23T04:30:00+00:00"
    jobs.daily(conn, True)
    assert pushed[-1] == "2026-10-23"  # asked for by hand


def test_on_the_phone_the_first_run_of_a_day_is_full_at_any_hour(conn, net, monkeypatch):
    monkeypatch.setenv("FD_LOCAL", "1")
    monkeypatch.setenv("FD_PRICES", "1")
    jobs.daily(conn)
    for day in ("21", "22"):
        net.calls.clear()
        net.time = f"2026-10-{day}T04:30:00+00:00"
        jobs.daily(conn)
        assert {"fx", "AAA"} <= set(net.calls)
        net.calls.clear()
        jobs.daily(conn)
        assert net.calls == []
