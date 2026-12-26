"""The phone version with a relay (FD_PRICES=1): the same answers must give the same rows as on a server."""
from datetime import date

import pytest

from test_brokers import BUY, HOLD_HEAD, make_xlsx, tx_rows
from test_local_mode import make

# one of today's units, as each source quotes it
PRICES = {"1159094": ("ILS", 36.0), "1183441": ("ILS", 2.5), "5117700": ("ILS", 1.8), "VOO": ("USD", 600.0),
          "SPY": ("USD", 700.0)}


@pytest.fixture
def fake_sources(monkeypatch):
    from app import sources
    today = date.today().isoformat()

    def rows(symbol):
        currency, price = PRICES[symbol]
        return currency, [("2026-10-01", price * 0.9), (today, price)]

    def maya(symbol):
        if symbol not in PRICES:
            raise sources.SourceError("unknown")
        currency, out = rows(symbol)
        if symbol.startswith("5"):  # a mutual fund: the source says agorot, and the real parser reads it
            out = sources.parse_maya_fund([{"tradeDate": d, "sellPrice": v * 100} for d, v in out])
        return currency, out

    def price_info(symbol):
        if symbol not in PRICES:
            raise sources.SourceError("unknown")
        currency, out = rows(symbol)
        return {"name": f"{symbol} fund", "currency": currency, "rows": out}

    def range_on(source, symbol, day):
        currency, price = PRICES[symbol]
        return currency, price * 0.9, price * 0.89, price * 0.91

    fakes = {
        "fetch_maya": maya, "fetch_price_info": price_info, "fetch_range_on": range_on,
        "fetch_price": lambda s: (price_info(s)["currency"], price_info(s)["rows"]),
        "fetch_maya_name": lambda s: f"Fund {s}", "fetch_fx_on": lambda currency, day: 3.5,
        "fetch_fx": lambda: [("2026-10-01", "USD", 3.5), (today, "USD", 3.6)],
        "fetch_cbs_cpi": lambda: [("2026-10", 108.0), ("2026-11", 108.2)],
        "fetch_fund_info": lambda source, n: {"name": f"Track {n}", "manager": "Harel",
                                              "rows": [("2026-10", 1.0), ("2026-11", 2.0)]},
        "fetch_fund_returns": lambda source, n: [("2026-10", 1.0), ("2026-11", 2.0)],
    }
    for name, fake in fakes.items():
        monkeypatch.setattr(sources, name, fake)


def phone(tmp_path, monkeypatch, prices=True):
    if prices:
        monkeypatch.setenv("FD_PRICES", "1")
    else:
        monkeypatch.delenv("FD_PRICES", raising=False)
    client = make(tmp_path, monkeypatch)
    from app import db
    conn = db.connect()
    with db.transaction(conn):
        db.set_setting(conn, "setup_done", "1")
    return client, conn


FUNDS = [
    {"bucket": "long_term", "symbol": "1159094", "shares": "40", "invested_date": "2026-10-12"},
    {"bucket": "short_term", "symbol": "5117700", "shares": "100", "invested_date": "2026-11-02"},
    {"bucket": "long_term", "symbol": "VOO", "shares": "7", "invested_date": "2026-10-12"},
    {"bucket": "hishtalmut", "symbol": "12256", "balance": "50,000"},
    {"bucket": "pension", "symbol": "14193", "balance": "90,000"},
]


def buy(symbol, day, units, price, total):
    return ["Fund " + symbol, symbol, BUY[2], day, day, units, price, *BUY[7:11], total, total, BUY[13]]


def broker_files():
    trades = tx_rows(buy("1183441", "12/10/2026", "30", "225", "67.5"), buy("1183441", "03/11/2026", "10", "240", "24"),
                     buy("1148907", "05/11/2026", "5", "3,550", "177.5"))
    held = [HOLD_HEAD, ["Fund 1183441", "1183441", "250", "50", "125", "125", "0", "0", "200"],
            ["Fund 1148907", "1148907", "3,600", "5", "180", "180", "0", "0", "3,550"]]
    return {"transactions": ("t.xlsx", make_xlsx(trades)), "holdings": ("h.xlsx", make_xlsx(held))}


def import_files(client, files, broker="excellence", **choices):
    r = client.post("/accounts/import", data={"broker": broker}, files=files, follow_redirects=False)
    assert r.headers["location"] == "/accounts/import/preview"
    take = {"take_1183441": "on", "take_1148907": "on", **choices}
    return client.post("/accounts/import/confirm", data=take, follow_redirects=False).headers["location"]


def use(client, conn):
    from app import jobs
    jobs.daily(conn)
    for fund in FUNDS:
        assert client.post("/accounts", data=fund, follow_redirects=False).status_code == 303
    import_files(client, broker_files())
    jobs.daily(conn)


def rows(conn):
    def all_(sql):
        return sorted((tuple(r) for r in conn.execute(sql)), key=repr)
    account = "(SELECT symbol FROM accounts WHERE accounts.id = account_id)"
    return {
        "accounts": all_("SELECT name, bucket, portfolio, institution, price_source, symbol, currency, shares, invested, "
                         "invested_date, invested_fx, tracked_since, tracked_units, tracked_basis, tracked_fx, "
                         "exposure_market, exposure_currency FROM accounts"),
        "snapshots": all_(f"SELECT {account}, date, balance, kind FROM snapshots"),
        "trades": all_(f"SELECT {account}, date, action, units, amount, fee, estimated FROM trades"),
        "market_data": all_("SELECT source, symbol, date, kind, value, currency FROM market_data"),
        "fx": all_("SELECT date, currency, rate FROM fx"),
    }


def test_the_phone_saves_what_the_server_saves(client, tmp_path, monkeypatch, fake_sources):
    use(client, client.db)
    server = rows(client.db)
    use(*phone(tmp_path, monkeypatch))
    from app import db
    saved = rows(db.connect())
    for table in server:
        assert saved[table] == server[table], table
    shares = {a[5]: a[7] for a in saved["accounts"]}
    assert shares == {"1159094": 40, "5117700": 100, "VOO": 7, "12256": None, "14193": None, "1183441": 50, "1148907": 5}
    assert len(saved["snapshots"]) == 7 and len(saved["trades"]) >= 3


def test_prices_turn_the_fields_and_links_on(tmp_path, monkeypatch):
    client, _ = phone(tmp_path, monkeypatch)
    form = client.get("/accounts/add?g=long_term").text
    assert "data-local" not in form and "<label data-units>" in form and "add-several" in form
    client, _ = phone(tmp_path, monkeypatch, prices=False)
    form = client.get("/accounts/add?g=long_term").text
    assert "data-local" in form and "add-several" not in form


def test_setup_takes_priced_funds(tmp_path, monkeypatch, fake_sources):
    monkeypatch.setenv("FD_PRICES", "1")
    client = make(tmp_path, monkeypatch)
    assert "data-track" in client.get("/setup?step=accounts").text
    assert 'data-lookup="setup"' in client.get("/setup?step=funds").text
    client.post("/setup/goals", data={"understood": "on"})
    client.post("/setup/funds", data={"kind": "stocks", "place": "long_term", "symbol": "VOO", "units": "2"})
    assert client.post("/setup/finish").headers["location"] == "/"
    from app import db
    conn = db.connect()
    assert tuple(conn.execute("SELECT price_source, shares FROM accounts").fetchone()) == ("yahoo", 2)
    assert [s[2] for s in rows(conn)["snapshots"]] == [2 * 600 * 360]


def test_funds_from_before_prices_follow_them_from_their_balance(tmp_path, monkeypatch, fake_sources):
    client, conn = phone(tmp_path, monkeypatch, prices=False)
    client.post("/accounts", data={"bucket": "long_term", "symbol": "VOO", "balance": "20,000"})
    client.post("/accounts", data={"bucket": "pension", "symbol": "14193", "balance": "90,000"})
    client.post("/accounts", data={"bucket": "long_term", "name": "Jar", "symbol": "my jar", "balance": "500"})
    client.post("/accounts", data={"bucket": "long_term", "symbol": "1159094"})  # no balance typed
    typed = rows(conn)["snapshots"]
    monkeypatch.setenv("FD_PRICES", "1")
    from app import estimates, jobs
    jobs.daily(conn)
    jobs.daily(conn, full=True)  # once only
    accounts = {a["name"]: a for a in conn.execute("SELECT * FROM accounts")}
    assert sorted((a["symbol"], a["price_source"]) for a in accounts.values()) == [
        ("1159094", "maya"), ("14193", "pensianet"), ("MY JAR", ""), ("VOO", "yahoo")]
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE action = 'price_source_filled'").fetchone()[0] == 3
    assert rows(conn)["snapshots"] == typed  # the estimate never replaces what was typed
    empty = next(a for a in accounts.values() if a["symbol"] == "1159094")
    values = estimates.current_values(conn)
    assert empty["id"] not in values or estimates.untyped(values[empty["id"]][0], empty)
    assert "−100" not in client.get("/accounts/goal/long_term").text


def test_a_fund_added_by_units_offline_is_valued_later(tmp_path, monkeypatch, fake_sources):
    client, conn = phone(tmp_path, monkeypatch)
    from app import jobs, sources
    working = sources.fetch_price_info

    def down(symbol):
        raise sources.SourceError("offline")

    monkeypatch.setattr(sources, "fetch_price_info", down)
    assert client.post("/accounts", data={"bucket": "long_term", "symbol": "VOO", "shares": "2"}).status_code == 303
    assert not rows(conn)["snapshots"]
    monkeypatch.setattr(sources, "fetch_price_info", working)
    jobs.daily(conn)
    acc = conn.execute("SELECT * FROM accounts").fetchone()
    assert [s[2] for s in rows(conn)["snapshots"]] == [2 * 600 * 360]
    assert acc["tracked_units"] == 2 and acc["tracked_basis"] == 2 * 600 * 360


@pytest.mark.parametrize("holdings", [True, False])
def test_reimport_after_prices_turn_on(client, tmp_path, monkeypatch, fake_sources, holdings):
    def files():
        out = broker_files()
        if not holdings:
            del out["holdings"]
        return out

    def facts(conn):
        r = rows(conn)
        return [(a[5], a[4], a[7], a[8], a[9]) for a in r["accounts"]], r["trades"]

    import_files(client, files())
    fresh = facts(client.db)
    phone_client, conn = phone(tmp_path, monkeypatch, prices=False)
    import_files(phone_client, files())
    for acc in conn.execute("SELECT id FROM accounts").fetchall():
        phone_client.post(f"/accounts/{acc['id']}/set", data={"field": "balance", "value": "1,000"})
    assert [a[2] for a in facts(conn)[0]] == [None, None]
    monkeypatch.setenv("FD_PRICES", "1")
    for _ in range(2):  # a second import changes nothing
        import_files(phone_client, files())
        assert facts(conn) == fresh


def test_a_late_currency_keeps_a_cpi_tax_index_picked_by_hand(conn):
    from app import jobs, lookup, tax
    conn.execute("INSERT INTO accounts (id, name, bucket, price_source, symbol, currency, tax_method) "
                 "VALUES (1, 'x', 'long_term', 'yahoo', 'VOO', 'ILS', 'ils_cpi')")
    lookup.cache_rows(conn, "yahoo", "VOO", "price", "USD", [("2026-12-01", 100.0)])
    conn.commit()
    jobs.set_quoted_currencies(conn)
    account = conn.execute("SELECT * FROM accounts WHERE id = 1").fetchone()
    assert account["currency"] == "USD" and tax.index_used(account) == "CPI"


def test_an_adopted_us_ticker_follows_price_and_rate_and_is_taxed_in_dollars(tmp_path, monkeypatch):
    _, conn = phone(tmp_path, monkeypatch)
    from app import db, estimates, jobs, lookup, logic, tax
    with db.transaction(conn):
        conn.execute("INSERT INTO accounts (id, name, bucket, symbol, currency) VALUES (1, 'x', 'long_term', 'VOO', 'ILS')")
        conn.execute("INSERT INTO snapshots (id, account_id, date, balance, kind, created_at) VALUES (1, 1, '2026-12-01', 100000, 'entered', ?)", (db.now(),))
        conn.executemany("INSERT INTO fx (date, currency, rate) VALUES (?, 'USD', ?)", [("2026-12-01", 3.0), ("2026-12-20", 3.3)])
    jobs.adopt_sources(conn)
    lookup.cache_rows(conn, "yahoo", "VOO", "price", "USD", [("2026-12-01", 100.0), ("2026-12-20", 110.0)])
    account = lambda: conn.execute("SELECT * FROM accounts WHERE id = 1").fetchone()
    # 1,000 shekels x (110 / 100) x (3.3 / 3.0)
    assert estimates.estimate(conn, account(), logic.latest_balances(conn)[1]).value == 121000
    jobs.set_quoted_currencies(conn)
    assert account()["currency"] == "USD" and tax.index_used(account()) == "USD"
