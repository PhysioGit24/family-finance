"""Adding a fund by its TASE number or ticker, and the overview chart starting on day one."""
import asyncio
import json
import re
import urllib.request
from datetime import date, datetime

import pytest

from app import lookup, projection, sources
from conftest import plain
from conftest import row_id


def _no_network(monkeypatch):
    def boom(*a, **k):
        raise sources.SourceError("offline")
    for name in ("fetch_price_info", "fetch_maya", "fetch_fund_info", "fetch_price_on", "fetch_fx_on"):
        monkeypatch.setattr(sources, name, boom)
    monkeypatch.setattr(sources, "fetch_maya_name", lambda s: None)


def test_ticker_fills_name_currency_and_exposure(conn, monkeypatch):
    _no_network(monkeypatch)
    monkeypatch.setattr(sources, "fetch_price_info", lambda s: {
        "name": "Vanguard S&P 500 ETF", "currency": "USD", "rows": [("2026-10-10", 600.0), ("2026-10-17", 612.5)]})
    out = lookup.lookup(conn, "voo", "long_term")
    assert out["found"] and out["price_source"] == "yahoo" and out["symbol"] == "VOO"
    assert out["name"] == "Vanguard S&P 500 ETF" and out["currency"] == "USD" and out["price"] == 612.5
    assert out["exposure_market"] == "us_large" and out["exposure_currency"] == "USD"
    cached = conn.execute("SELECT value FROM market_data WHERE source='yahoo' AND symbol='VOO' ORDER BY date DESC").fetchone()
    assert cached["value"] == 612.5


def test_tase_number_uses_maya_and_hebrew_names(conn, monkeypatch):
    _no_network(monkeypatch)
    monkeypatch.setattr(sources, "fetch_maya", lambda s: ("ILS", [("2026-10-16", 31.2)]))
    monkeypatch.setattr(sources, "fetch_maya_name", lambda s: "קסם S&P 500 נאסד\"ק 100")
    out = lookup.lookup(conn, "1183441")
    assert out["price_source"] == "maya" and out["currency"] == "ILS"
    assert out["exposure_market"] == "us_tech" and out["exposure_currency"] == "USD"


def test_hishtalmut_number_uses_gemelnet(conn, monkeypatch):
    _no_network(monkeypatch)
    monkeypatch.setattr(sources, "fetch_fund_info", lambda src, n: {
        "name": "חברה לדוגמה השתלמות מסלול S&P 500", "manager": "חברה לדוגמה", "rows": [("2026-08", 1.1), ("2026-09", 2.3)]}
        if src == "gemelnet" else (_ for _ in ()).throw(sources.SourceError("no")))
    out = lookup.lookup(conn, "13342", "hishtalmut")
    assert out["price_source"] == "gemelnet" and out["institution"] == "חברה לדוגמה" and out["last_return"] == 2.3
    # The same number typed under another bucket: Maya fails, Gemel-Net finds it.
    assert lookup.lookup(conn, "13342", "long_term")["price_source"] == "gemelnet"


def test_not_found_is_a_message_not_an_error(conn, monkeypatch):
    _no_network(monkeypatch)
    out = lookup.lookup(conn, "ZZZZ")
    assert not out["found"] and "by hand" in out["message"]


def test_lookup_endpoint(client, monkeypatch):
    _no_network(monkeypatch)
    monkeypatch.setattr(sources, "fetch_price_info", lambda s: {"name": "Gold ETF", "currency": "USD", "rows": [("2026-10-17", 200.0)]})
    data = client.get("/funds/lookup", params={"q": "GLD"}).json()
    assert data["found"] and data["exposure_market"] == "gold"


def test_save_with_only_a_ticker_fills_the_rest(client, monkeypatch):
    _no_network(monkeypatch)
    monkeypatch.setattr(sources, "fetch_price_info", lambda s: {
        "name": "iShares Core S&P 500", "currency": "USD", "rows": [("2026-10-17", 100.0)]})
    client.db.execute("INSERT INTO fx (date, currency, rate) VALUES ('2026-10-17', 'USD', 3.5)")
    client.db.commit()
    r = client.post("/accounts", data={"symbol": "cspx", "bucket": "long_term", "shares": "10"}, follow_redirects=False)
    assert r.status_code == 303
    acc = client.db.execute("SELECT * FROM accounts").fetchone()
    assert (acc["name"], acc["price_source"], acc["symbol"], acc["currency"]) == ("iShares Core S&P 500", "yahoo", "CSPX", "USD")
    assert acc["exposure_market"] == "us_large"
    snap = client.db.execute("SELECT balance FROM snapshots WHERE account_id = ?", (acc["id"],)).fetchone()
    assert snap["balance"] == 10 * 100 * 350  # 10 units x $100 x 3.5, in agorot


def test_save_offline_still_infers_the_source(client, monkeypatch):
    _no_network(monkeypatch)
    client.post("/accounts", data={"symbol": "5112628", "bucket": "short_term"})
    acc = client.db.execute("SELECT * FROM accounts").fetchone()
    assert (acc["name"], acc["price_source"]) == ("5112628", "maya")


def test_add_fund_form_leads_with_the_number(client):
    assert 'href="/accounts/add?g=long_term"' in client.get("/accounts?g=long_term").text
    html = client.get("/accounts/add?g=long_term").text
    assert "Fund name, number or ticker" in html and 'data-lookup="add"' in html
    assert 'aria-controls="fund-matches"' in html and 'role="listbox"' in html
    assert html.index('name="symbol"') < html.index('name="name"')


def test_chart_shows_from_the_first_entered_balance(client):
    client.post("/accounts", data={"name": "Bank deposit", "bucket": "emergency"})
    acc_id = client.db.execute("SELECT id FROM accounts").fetchone()["id"]
    client.db.execute("INSERT INTO snapshots (account_id, date, balance, kind, created_at) VALUES (?, ?, 5000000, 'entered', 'x')",
                      (acc_id, date.today().isoformat()))
    client.db.commit()
    html = client.get("/").text
    assert 'class="chart trend' in html and "The line grows from here" in html


def test_value_history_mixes_estimates_and_ends_today(conn):
    conn.execute("INSERT INTO accounts (name, bucket) VALUES ('Fund', 'long_term')")
    conn.executemany("INSERT INTO snapshots (account_id, date, balance, kind, created_at) VALUES (1, ?, ?, ?, 'x')",
                     [("2026-10-01", 1000, "entered"), ("2026-10-05", 1100, "estimated")])
    hist = projection.value_history(conn, days=365, today=date(2026, 10, 8))
    assert [d for d, _ in hist] == ["2026-10-01", "2026-10-05", "2026-10-08"]
    assert hist[1][1] == 1100


def test_manual_fund_with_a_balance(client, monkeypatch):
    _no_network(monkeypatch)
    r = client.post("/accounts", data={"name": "Bank deposit", "bucket": "emergency", "balance": "50,000",
                                       "return_to": "/accounts?g=emergency"}, follow_redirects=False)
    assert r.headers["location"] == "/accounts?g=emergency"
    acc = client.db.execute("SELECT * FROM accounts").fetchone()
    assert acc["price_source"] == ""
    snap = client.db.execute("SELECT balance, kind FROM snapshots WHERE account_id = ?", (acc["id"],)).fetchone()
    assert (snap["balance"], snap["kind"]) == (5000000, "entered")


def _fund(client, name, bucket="long_term", **extra):
    client.post("/accounts", data={"name": name, "bucket": bucket, **extra})
    return client.db.execute("SELECT id FROM accounts WHERE name = ?", (name,)).fetchone()["id"]


def test_edit_all_funds_of_a_bucket_on_one_screen(client, monkeypatch):
    _no_network(monkeypatch)
    a = _fund(client, "Fund A", price_source="yahoo", symbol="AAA")
    b = _fund(client, "Fund B")
    client.db.execute("INSERT INTO market_data VALUES ('yahoo', 'AAA', '2026-10-17', 'price', 10.0, 'ILS', 'x')")
    client.db.commit()
    page = client.get("/accounts/goal/long_term").text
    assert f'name="units_{a}"' in page and f'name="units_{b}"' not in page  # Fund B has no market price
    r = client.post("/accounts/goal/long_term/funds", data={
        f"units_{a}": "100", f"invested_{a}": "900", f"target_{a}": "60",
        f"invested_{b}": "5,000", f"target_{b}": "30"}, follow_redirects=False)
    assert r.headers["location"] == "/accounts/goal/long_term?saved=1"
    rows = {x["id"]: x for x in client.db.execute("SELECT * FROM accounts")}
    assert (rows[a]["shares"], rows[a]["invested"], rows[a]["target_pct"]) == (100, 90000, 60)
    assert (rows[b]["shares"], rows[b]["invested"], rows[b]["target_pct"]) == (None, 500000, 30)
    bal = client.db.execute("SELECT balance FROM snapshots WHERE account_id = ?", (a,)).fetchone()["balance"]
    assert bal == 100000  # 100 units x ₪10
    page = client.get("/accounts/goal/long_term").text
    assert "Targets add up to" in page and "90%" in page and "Targets should add up to 100%." in page


def test_bad_number_in_the_editor_is_explained(client):
    a = _fund(client, "Fund A")
    r = client.post("/accounts/goal/long_term/funds", data={f"invested_{a}": "abc"}, follow_redirects=True)
    assert "Check the numbers for Fund A" in r.text


def test_todays_map_and_the_funds_tab_add_up_to_the_accounts_page(client):
    lt = _fund(client, "Long fund")
    ira = _fund(client, "IRA fund", bucket="ira")
    for acc, bal in ((lt, 1000000), (ira, 400000)):
        client.db.execute("INSERT INTO snapshots (account_id, date, balance, kind, created_at) VALUES (?, date('now'), ?, 'entered', 'x')", (acc, bal))
    client.db.commit()
    assert "₪10,000" in client.get("/").text  # the hero: the IRA is locked
    assert "71%" in client.get("/funds").text.split('id="map"')[1]  # the long fund's share of today's map
    assert "₪10,000" in client.get("/funds?g=long_term").text and "IRA fund" not in client.get("/funds?g=long_term").text
    assert "₪4,000" in client.get("/funds?g=hishtalmut_ira").text  # IRA sits with Hishtalmut, not inside long-term


def test_fund_edit_page(client):
    a = _fund(client, "Fund A")
    html = client.get(f"/accounts/{a}/edit").text
    assert "Fund A" in html and 'value="target"' in html and "More details" not in html and "nvested" not in html
    assert client.get("/accounts/9999/edit").status_code == 404


def _locked_session_with_a_buy(client, units=None, amount=150000, action="buy", shares=10.0):
    from app import logic
    acc = _fund(client, "Fund A")
    client.db.execute("UPDATE accounts SET shares = ?, invested = 100000, price_source = '', unit_price = 10000 WHERE id = ?", (shares, acc))
    client.db.execute("INSERT INTO snapshots (account_id, date, balance, kind, created_at) VALUES (?, date('now'), 100000, 'entered', 'x')", (acc,))
    s = logic.get_or_create_session(client.db, "2026-09")
    client.db.execute("INSERT INTO transfers (session_id, description, amount, account_id, units, action) VALUES (?, 'Buy', ?, ?, ?, ?)",
                      (s["id"], amount, acc, units, action))
    client.db.execute("UPDATE sessions SET status = 'approved', approved_at = '2026-10-01' WHERE id = ?", (s["id"],))
    client.db.commit()
    return acc, client.db.execute("SELECT id FROM transfers").fetchone()["id"]


def _acc(client, acc):
    a = client.db.execute("SELECT shares, invested FROM accounts WHERE id = ?", (acc,)).fetchone()
    bal = client.db.execute("SELECT balance FROM snapshots WHERE account_id = ? ORDER BY id DESC LIMIT 1", (acc,)).fetchone()["balance"]
    return a["shares"], a["invested"], bal


def test_ticking_a_buy_adds_units_and_money_and_undo_reverses(client):
    acc, t = _locked_session_with_a_buy(client, units=15)
    page = client.get("/session/2026-09").text
    assert re.search(r'name="units"[^>]*value="15"', page)
    client.post(f"/transfers/{t}", data={"done": "1", "units": "14", "amount": "1,420"})
    assert _acc(client, acc) == (24, 100000 + 142000, 100000 + 142000)  # what was actually bought
    client.post(f"/transfers/{t}", data={"done": "0"})
    assert _acc(client, acc) == (10, 100000, 100000)


def test_ticking_a_move_adds_the_amount_to_the_balance(client):
    acc, t = _locked_session_with_a_buy(client, shares=None)
    client.db.execute("UPDATE accounts SET shares = NULL WHERE id = ?", (acc,))
    client.db.commit()
    client.post(f"/transfers/{t}", data={"done": "1"})
    assert _acc(client, acc) == (None, 250000, 250000)


def test_ticking_a_sell_takes_units_and_its_share_of_invested(client):
    acc, t = _locked_session_with_a_buy(client, units=5, amount=50000, action="sell")
    client.post(f"/transfers/{t}", data={"done": "1"})
    assert _acc(client, acc) == (5, 50000, 50000)


def test_session_opens_on_balances_for_typed_in_funds(client):
    acc = _fund(client, "Bank deposit", bucket="emergency")
    priced = _fund(client, "Priced")
    client.db.execute("UPDATE accounts SET shares = 5 WHERE id = ?", (priced,))
    client.db.commit()
    page = client.get("/session/2026-10").text
    assert "First, today&#39;s balances" in page and f'name="acc_{acc}"' in page and "Priced" not in page.split("First, today")[1]
    r = client.post("/session/2026-10/balances", data={f"acc_{acc}": "30,000"}, follow_redirects=False)
    assert r.headers["location"] == "/session/2026-10?step=amount"
    assert "How much can you put aside" in client.get("/session/2026-10").text  # balances done, so it moves on


def test_add_several_funds_at_once(client, monkeypatch):
    _no_network(monkeypatch)
    monkeypatch.setattr(sources, "fetch_price_info", lambda s: {
        "name": f"{s} ETF", "currency": "ILS", "rows": [("2026-10-17", 10.0)]})
    assert 'href="/accounts/add-several?g=long_term"' in client.get("/accounts/add?g=long_term").text
    assert 'name="symbol_0"' in client.get("/accounts/add-several?g=long_term").text
    r = client.post("/accounts/add-several", data={
        "bucket": "long_term", "symbol_0": "VOO", "units_0": "10", "invested_0": "90", "target_0": "70",
        "symbol_1": "QQQ", "units_1": "5", "target_1": "30", "symbol_2": ""}, follow_redirects=False)
    assert r.headers["location"] == "/accounts/goal/long_term?saved=1"
    rows = client.db.execute("SELECT name, symbol, shares, invested, target_pct FROM accounts ORDER BY id").fetchall()
    assert [tuple(x) for x in rows] == [("VOO ETF", "VOO", 10, 9000, 70), ("QQQ ETF", "QQQ", 5, None, 30)]
    bal = client.db.execute("SELECT balance FROM snapshots WHERE account_id = ?", (row_id(client.db, "accounts", 1),)).fetchone()["balance"]
    assert bal == 10000  # 10 units x ₪10


def test_add_several_explains_a_row_it_cant_value(client, monkeypatch):
    _no_network(monkeypatch)
    r = client.post("/accounts/add-several", data={"bucket": "long_term", "name_0": "Deposit", "units_0": "3"})
    assert "has no daily price" in r.text


def test_overview_leads_with_savings_and_todays_change(client):
    from datetime import timedelta
    lt = _fund(client, "Long fund")
    pen = _fund(client, "Pension", bucket="pension")
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    for acc, d, bal in ((lt, yesterday, 1000000), (lt, date.today().isoformat(), 1050000), (pen, yesterday, 9000000)):
        client.db.execute("INSERT INTO snapshots (account_id, date, balance, kind, created_at) VALUES (?, ?, ?, 'entered', 'x')", (acc, d, bal))
    client.db.commit()
    hero = plain(client.get("/").text)
    assert "Ours to use" in hero and '<span class="cur">₪</span>10,500' in hero and "+₪500 (+5.00%)" in hero and ">today<" in hero
    assert "₪100,500" not in hero  # with pension is Net worth's

    # Once a month is approved, the one change counts from that day.
    client.db.execute("INSERT INTO sessions (month, status, approved_at, created_at) VALUES ('2000-01', 'approved', ?, 'x')", (yesterday,))
    client.db.commit()
    hero = plain(client.get("/").text).split('class="hero"')[1].split("</section>")[0]
    assert "+₪500 (+5.00%)" in hero and "since " in hero and hero.count('class="nowrap"') == 1


def test_alerts_read_plainly_link_and_group_balances(conn):
    from app import alerts
    for name in ("Bank", "Deposit", "Cash"):
        conn.execute("INSERT INTO accounts (name, bucket) VALUES (?, 'emergency')", (name,))
    shown = alerts.display(conn, date(2026, 10, 17))
    msgs = {a["message"]: a["href"] for a in shown}
    assert msgs["September's session isn't approved yet."] == "/session/2026-09"
    assert msgs["3 balances need updating: Bank, Deposit and Cash."] == "/session?step=balances"


def test_calculator_plans_buys_and_records_them_and_accounts_does_not(client, monkeypatch):
    _no_network(monkeypatch)
    a = _fund(client, "Fund A", price_source="yahoo", symbol="AAA")
    client.db.execute("INSERT INTO market_data VALUES ('yahoo', 'AAA', '2026-10-17', 'price', 100.0, 'ILS', 'x')")
    client.db.execute("UPDATE accounts SET target_pct = 100, shares = 10, invested = 100000 WHERE id = ?", (a,))
    client.db.execute("INSERT INTO snapshots (account_id, date, balance, kind, created_at) VALUES (?, date('now'), 100000, 'entered', 'x')", (a,))
    client.db.commit()
    for bucket in ("short_term", "long_term", "ira"):
        page = client.get(f"/accounts?g={bucket}").text
        assert "Money to invest" not in page and 'name="amount"' not in page
    page = client.get("/calculator?portfolio=long_term&amount=1000").text
    assert "Record these purchases as done" in page
    r = client.post("/accounts/record-plan", data={"group": "long_term", "amount": "1000"}, follow_redirects=False)
    assert r.headers["location"] == "/accounts?g=long_term&recorded=1"
    acc = client.db.execute("SELECT shares, invested FROM accounts WHERE id = ?", (a,)).fetchone()
    assert (acc["shares"], acc["invested"]) == (20, 200000)


def test_pension_page_in_the_wallet_design(client):
    a = _fund(client, "Sample Hishtalmut", bucket="hishtalmut", opened_on="2022-03-01")
    _fund(client, "Sample Pension", bucket="pension")
    client.post(f"/accounts/{a}/set", data={"field": "balance", "value": "80,000"})
    page = client.get("/retirement").text
    assert "Pension + Keren Hishtalmut" in page and "₪80,000" in page and f'href="/accounts/{a}/edit"' in page
    assert "Save balances" not in page and "Balance today" in client.get(f"/accounts/{a}/edit").text
    assert 'href="/accounts/add?g=hishtalmut"' in page and "Withdrawable tax-free from 1 Mar 2028" in page
    add = client.get("/accounts/add?g=hishtalmut").text
    assert '<option value="hishtalmut" selected>' in add and 'value="/retirement"' in add


def test_year_end_card_only_around_new_year():
    from app import year
    assert year.offered_year(date(2026, 12, 20)) == 2026 and year.offered_year(date(2027, 1, 31)) == 2026
    assert year.offered_year(date(2026, 12, 14)) is None and year.offered_year(date(2026, 10, 19)) is None


# ---- tapping a fund on Accounts opens its own name and update ----------------------------

def test_accounts_row_shows_own_name_number_share_and_total_only(client, monkeypatch):
    _no_network(monkeypatch)
    a = _fund(client, "TASE 5117700", bucket="emergency", price_source="maya", symbol="5117700")
    _fund(client, "Elsewhere", bucket="short_term")
    client.db.execute("INSERT INTO market_data VALUES ('maya', '5117700', ?, 'price', 121.0, 'ILS', 'x')", (date.today().isoformat(),))
    client.db.commit()
    form = {"id": a, "bucket": "emergency", "price_source": "maya", "symbol": "5117700", "shares": "100",
            "return_to": "/accounts?g=emergency", "exposure_index": ""}
    r = client.post("/accounts", data={**form, "name": "איילון קרן כספית"}, follow_redirects=False)
    assert r.headers["location"] == "/accounts?g=emergency"
    page = client.get("/accounts?g=emergency").text
    assert "איילון קרן כספית" in page and "5117700</bdi> · </span>100% of this bucket" in page and "₪12,100" in page
    assert "units ×" not in page and "Update balances" not in page and "Elsewhere" not in page
    assert f'href="/accounts/{a}/edit"' in page


def test_renaming_keeps_exposure_and_records_no_balance(client, monkeypatch):
    _no_network(monkeypatch)
    from app import exposure, makeup
    a = _fund(client, "iShares Core MSCI Europe UCITS ETF EUR", price_source="maya", symbol="1159094")
    client.db.execute("INSERT INTO market_data VALUES ('maya', '1159094', ?, 'price', 100.0, 'ILS', 'x')", (date.today().isoformat(),))
    client.db.commit()
    form = {"id": a, "bucket": "long_term", "price_source": "maya", "symbol": "1159094", "shares": "10", "exposure_index": ""}
    client.post("/accounts", data={**form, "name": "iShares Core MSCI Europe UCITS ETF EUR"})
    before = client.db.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0]
    client.post("/accounts", data={**form, "name": "אירופה"})
    acc = client.db.execute("SELECT * FROM accounts WHERE id = ?", (a,)).fetchone()
    assert acc["name"] == "אירופה" and makeup.profile_key(acc) == "europe"
    assert "United Kingdom" in exposure.breakdown(client.db, "country")
    assert client.db.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0] == before


def test_updating_a_balance_on_the_funds_page_even_after_the_month_is_locked(client):
    a = _fund(client, "Bank deposit", bucket="emergency")
    page = client.get(f"/accounts/{a}/edit").text
    assert "Balance today" in page
    form = {"id": a, "name": "Bank deposit", "bucket": "emergency", "return_to": "/accounts?g=emergency"}
    client.post("/accounts", data={**form, "balance": "50,000"})
    assert "₪50,000" in client.get("/accounts?g=emergency").text
    client.db.execute("UPDATE sessions SET status = 'approved', approved_at = 'x'")
    client.db.commit()
    assert client.post("/accounts", data={**form, "balance": "60,000"}).status_code == 200
    assert "₪60,000" in client.get("/accounts?g=emergency").text


def test_a_fund_inside_an_account_opens_and_updates_too(client):
    a = _fund(client, "IRA", bucket="ira")
    h = client.db.execute("INSERT INTO holdings (account_id, name) VALUES (?, 'Snp500 etf')", (a,)).lastrowid
    client.db.commit()
    assert f'href="/accounts/holdings/{h}/edit"' in client.get("/accounts?g=ira").text
    assert "Snp500 etf" in client.get(f"/accounts/holdings/{h}/edit").text
    r = client.post(f"/accounts/holdings/{h}", data={"name": "סנופי", "balance": "1,500"}, follow_redirects=False)
    assert r.headers["location"] == f"/accounts/holdings/{h}/edit?saved=1"
    page = client.get("/accounts?g=ira").text
    assert "סנופי" in page and "₪1,500" in page
    assert "error" in client.post(f"/accounts/holdings/{h}", data={"name": "x", "balance": "abc"}, follow_redirects=False).headers["location"]


def test_tapping_a_fund_edits_its_target_too(client):
    a, b = _fund(client, "Fund A", bucket="emergency"), _fund(client, "Fund B", bucket="emergency")
    for acc, balance in ((a, "60,000"), (b, "40,000")):
        client.post("/accounts", data={"id": acc, "name": f"Fund {acc}", "bucket": "emergency", "balance": balance, "target_pct": "40"})
    page = client.get(f"/accounts/{a}/edit").text
    assert 'value="target"' in page and 'value="40"' in page and "add up to 40%, so 60% here completes it" in page
    wallet = client.get("/accounts?g=emergency").text
    assert "60.0% now · target 40%" in wallet and "Above" in wallet and "On target" in wallet
    client.post("/accounts", data={"id": a, "name": "Fund 1", "bucket": "emergency", "target_pct": "", "full_form": "1"})
    assert client.db.execute("SELECT target_pct FROM accounts WHERE id = ?", (a,)).fetchone()[0] == 0


def test_a_fund_inside_an_account_has_a_target_too(client):
    acc = _fund(client, "IRA", bucket="ira")
    h = client.db.execute("INSERT INTO holdings (account_id, name, target_pct) VALUES (?, 'Inner', 50)", (acc,)).lastrowid
    client.db.commit()
    assert 'value="50"' in client.get(f"/accounts/holdings/{h}/edit").text
    client.post(f"/accounts/holdings/{h}", data={"name": "Inner", "target_pct": "", "full_form": "1"})
    assert client.db.execute("SELECT target_pct FROM holdings").fetchone()[0] == 0
    r = client.post(f"/accounts/holdings/{h}", data={"name": "Inner", "target_pct": "150"}, follow_redirects=False)
    assert "error" in r.headers["location"]


def test_a_failed_lookup_keeps_the_detail_on_the_server(client, monkeypatch, capsys):
    def fail(symbol):
        raise sources.SourceError("Yahoo: unexpected response (internal detail)")
    monkeypatch.setattr(sources, "fetch_price_info", fail)
    page = client.get("/funds/lookup?q=abc")
    assert page.json() == {"found": False, "message": "Couldn't find abc right now. You can still fill it in by hand."}
    assert "internal detail" in capsys.readouterr().err


def test_words_are_never_sent_to_a_price_source(conn, monkeypatch):
    sent = []
    monkeypatch.setattr(sources, "fetch_price_info", lambda s: sent.append(s) or {"name": "", "currency": "USD", "rows": [("2026-10-17", 1.0)]})
    for words in ("my savings account", "Harel Hishtalmut", "חיסכון", "Dana, joint", "St. John fund"):
        assert not lookup.lookup(conn, words)["found"] and lookup.infer_source(words, "long_term") == ""
    assert sent == []
    for ticker in ("VOO", "BRK-B", "^GSPC", "ILS=X", "GC=F", "M&M.NS", "0700.HK", "AAPL250117C00150000"):
        assert lookup.lookup(conn, ticker)["found"], ticker
    assert len(sent) == 8


def _hanging_sites(monkeypatch):
    """Sites that never answer; notes for each call whether it ran on the event loop and had a time limit."""
    calls = []

    def hang(req, timeout=None, **k):
        try:
            asyncio.get_running_loop()
            on_loop = True
        except RuntimeError:
            on_loop = False
        calls.append((on_loop, sources._budget.get()))
        raise TimeoutError("timed out")

    monkeypatch.setattr(urllib.request, "urlopen", hang)
    return calls


@pytest.mark.parametrize("path, data", [
    ("/funds/lookup?q=VOO", None),  # a plain handler: the limit has to reach its thread
    ("/accounts", {"name": "x", "bucket": "long_term", "symbol": "VOO", "shares": "3", "invested_date": "2026-01-05"}),
    ("/accounts/add-several", {"bucket": "long_term", "symbol_0": "1183441", "symbol_1": "1183442"}),
    ("/accounts/import/confirm", {"take_1183450": "1"}),
    ("/setup/funds", {"symbol": "1183441", "kind": "stocks", "units": "5"}),
])
def test_lookups_in_a_request_are_limited_and_leave_the_loop_free(client, monkeypatch, path, data):
    if path == "/setup/funds":
        client.db.execute("DELETE FROM settings WHERE key = 'setup_done'")
    trade = {"symbol": "1183450", "name": "F", "date": "2026-01-05", "action": "buy", "units": 10, "amount": 100000,
             "fee": 0, "currency": "ILS", "uncertain": False, "rate": 1.0}
    draft = {"broker": "psagot", "on": "2026-10-01", "saved_at": datetime.now().isoformat(), "skipped": {}, "cash": None,
             "has_holdings": False, "funds": [{"symbol": "1183450", "name": "F", "trades": [trade], "units": 10,
             "lots": [{"date": "2026-01-05", "units": 10, "cost": 100000, "estimated": False}], "cost": 100000,
             "value": None, "flags": []}]}
    client.db.execute("INSERT INTO settings VALUES ('broker_import:Alex', ?)", (json.dumps(draft),))
    client.db.commit()
    calls = _hanging_sites(monkeypatch)
    r = client.post(path, data=data, follow_redirects=False) if data else client.get(path)
    assert r.status_code in (200, 303)
    assert calls and not any(on_loop for on_loop, _ in calls)
    budgets = {budget for _, budget in calls}
    assert len(budgets) == 1 and None not in budgets  # one deadline for the whole request


def test_a_save_finishes_when_the_time_for_lookups_is_up(client, monkeypatch):
    calls = _hanging_sites(monkeypatch)
    spent = sources.Budget
    monkeypatch.setattr(sources, "Budget", lambda *a, **k: spent(total=0))
    r = client.post("/accounts/add-several", data={"bucket": "long_term", "symbol_0": "1183441", "symbol_1": "VOO",
                    "units_1": "3"}, follow_redirects=False)
    assert r.status_code == 303 and "error" not in r.headers["location"] and not calls
    assert client.db.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 2
