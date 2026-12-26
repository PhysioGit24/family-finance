import io
import zipfile
from xml.sax.saxutils import escape

import pytest

from app import brokers
from app.brokers import BrokerFileError, read_xlsx
from conftest import plain


def _col(i):
    return chr(ord("A") + i)


def make_xlsx(rows, inline=False):
    """Minimal synthetic xlsx: text via shared strings (or inline), numbers plain."""
    shared, out = [], []
    for r, row in enumerate(rows, 1):
        cells = []
        for c, v in enumerate(row):
            ref = f"{_col(c)}{r}"
            if isinstance(v, (int, float)):
                cells.append(f'<c r="{ref}"><v>{v}</v></c>')
            elif inline:
                cells.append(f'<c r="{ref}" t="inlineStr"><is><t>{escape(v)}</t></is></c>')
            else:
                shared.append(v)
                cells.append(f'<c r="{ref}" t="s"><v>{len(shared) - 1}</v></c>')
        out.append(f'<row r="{r}">{"".join(cells)}</row>')
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    sheet = f'<worksheet {ns}><sheetData>{"".join(out)}</sheetData></worksheet>'
    sst = f'<sst {ns}>{"".join(f"<si><t>{escape(s)}</t></si>" for s in shared)}</sst>'
    wb = (f'<workbook {ns} xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
          '<sheets><sheet name="S" sheetId="1" r:id="rId1"/></sheets></workbook>')
    rels = ('<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="x" Target="worksheets/sheet1.xml"/></Relationships>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("xl/workbook.xml", wb)
        z.writestr("xl/_rels/workbook.xml.rels", rels)
        z.writestr("xl/worksheets/sheet1.xml", sheet)
        z.writestr("xl/sharedStrings.xml", sst)
    return buf.getvalue()


def test_read_xlsx_roundtrip():
    rows = [["שם נייר", "כמות"], ["X", 30]]
    assert read_xlsx(make_xlsx(rows)) == [["שם נייר", "כמות"], ["X", "30"]]
    assert read_xlsx(make_xlsx(rows, inline=True)) == [["שם נייר", "כמות"], ["X", "30"]]


def test_read_xlsx_rejects_non_xlsx():
    with pytest.raises(BrokerFileError):
        read_xlsx(b"not a zip")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("hello.txt", "x")
    with pytest.raises(BrokerFileError):
        read_xlsx(buf.getvalue())


TX_HEAD = ["שם נייר", "מספר נייר", "פעולה", "תאריך הזנה", "תאריך נכונות", "כמות", "שער", "שער המרה",
           'סכום מס בחו"ל', "סכום מס ישראל", "אחוז מס", "שווי כולל", "שווי כולל בשקלים", "עמלה"]
HOLD_HEAD = ["שם נייר", "מספר נייר", "שער אחרון", "כמות בתיק", "שווי אחזקה (₪)", "שווי במטבע",
             "שינוי יומי %", "שינוי יומי במטבע", "שער עלות"]
TITLES = [["דוח תנועות"], ["חשבון: 123-456789"], ["תאריך נכונות: 21/12/2026"], [""]]
BUY = ["איישרס.חMSCIEUR", "1159094", "ק/רצף", "12/10/2026", "12/10/2026", "30", "35,500", "1", "0", "0", "0",
       "10,650", "10,650", "7.46"]


def tx_rows(*rows):
    return TITLES + [TX_HEAD, *rows]


def test_parse_transactions_buys():
    trades, skipped, first, _ = brokers.parse_transactions(tx_rows(BUY), "excellence")
    assert trades == [brokers.Trade("1159094", "איישרס.חMSCIEUR", "2026-10-12", "buy", 30.0, 1_065_000, 746)]
    assert skipped == {} and first == "2026-10-12"


def test_parse_transactions_skips_cash_rows():
    def row(action, symbol="1"):
        return ["Y", symbol, action] + BUY[3:]
    rows = tx_rows(BUY, row("הפקדה"), row("ד.טפול"), row("ריבית"), row("העברה"),
                   row("ק/רצף", "9993983"), row("משהו חדש"))
    trades, skipped, _, _ = brokers.parse_transactions(rows, "excellence")
    assert len(trades) == 1
    assert sum(skipped.values()) == 6 and skipped["משהו חדש"] == 1


def test_parse_transactions_sell():
    sell = ["X", "1159094", "מ/רצף"] + BUY[3:]
    trades, _, _, _ = brokers.parse_transactions(tx_rows(sell), "excellence")
    assert trades[0].action == "sell" and trades[0].units == 30.0


def test_parse_transactions_foreign_rate_skipped():
    row = BUY[:7] + ["3.7"] + BUY[8:]
    trades, skipped, _, _ = brokers.parse_transactions(tx_rows(row), "excellence")
    assert trades == [] and skipped == {"foreign currency": 1}


def test_parse_holdings():
    row = ["X", "1186063", "28,420", "85", "24,157", "24,157", "0", "0", "22,073.32"]
    held = brokers.parse_holdings(TITLES + [HOLD_HEAD, row], "excellence")
    assert held == {"1186063": brokers.Held("1186063", "X", 85.0, 28420, 22073, 2_415_700)}


def test_wrong_file_errors():
    with pytest.raises(BrokerFileError, match="transactions"):
        brokers.parse_transactions(TITLES + [HOLD_HEAD], "excellence")
    with pytest.raises(BrokerFileError, match="holdings"):
        brokers.parse_holdings(tx_rows(BUY), "excellence")


def T(symbol, date, action, units, amount, fee=0):
    return brokers.Trade(symbol, "N" + symbol, date, action, units, amount, fee)


def test_header_match_ignores_extra_spaces():
    head = ["  שם   נייר", "מספר נייר "] + HOLD_HEAD[2:]
    row = ["X", "1186063", "28,420", "85", "24,157", "24,157", "0", "0", "22,073.32"]
    assert "1186063" in brokers.parse_holdings([head, row], "excellence")


def test_held_lots_fifo():
    trades = [T("1", "2024-01-01", "buy", 10, 9_000, 1_000), T("1", "2024-06-01", "buy", 10, 20_000),
              T("1", "2024-07-01", "sell", 15, 30_000)]
    assert brokers.held_lots(trades) == [brokers.Lot("2024-06-01", 5, 10_000, False)]


def test_combine_estimated_before_lot():
    held = {"1": brokers.Held("1", "N1", 100, 2000, 1500, 200_000)}
    (f,) = brokers.combine([T("1", "2024-03-01", "buy", 60, 96_000)], held, "2024-03-01")
    assert f.lots == [brokers.Lot("2024-02-29", 40, 54_000, True), brokers.Lot("2024-03-01", 60, 96_000, False)]
    assert (f.units, f.cost, f.value, f.flags) == (100, 150_000, 200_000, [])


def test_combine_estimated_falls_back_to_avg_cost():
    held = {"1": brokers.Held("1", "N1", 100, 2000, 1500, 200_000)}
    (f,) = brokers.combine([T("1", "2024-03-01", "buy", 60, 160_000)], held, "2024-03-01")
    assert f.lots[0] == brokers.Lot("2024-02-29", 40, 60_000, True)
    assert f.flags == ["estimate uses the broker's average cost"]


def test_combine_more_history_than_holdings():
    held = {"1": brokers.Held("1", "N1", 50, 2000, 1500, 100_000)}
    (f,) = brokers.combine([T("1", "2024-03-01", "buy", 60, 96_000)], held, "2024-03-01")
    assert f.flags == ["history shows more units than the holdings file"]
    assert f.lots == [brokers.Lot("2024-03-01", 60, 96_000, False)]


def test_combine_without_holdings():
    trades = [T("1", "2024-03-01", "buy", 60, 96_000), T("1", "2024-04-01", "sell", 10, 20_000)]
    (f,) = brokers.combine(trades, None, "2024-03-01")
    assert (f.units, f.value, len(f.lots), f.cost) == (50, None, 1, 80_000)


def test_combine_holdings_only_fund():
    held = {"2": brokers.Held("2", "H", 10, 2000, 1500, 20_000)}
    (f,) = brokers.combine([], held, "2024-03-01")
    assert f.lots == [brokers.Lot("2024-02-29", 10, 15_000, True)] and f.trades == []


def _plan(units=100, cost=150_000, value=200_000, symbol="1183441", trades=None):
    lots = [brokers.Lot("2024-01-01", units / 2, cost // 2, False), brokers.Lot("2024-03-01", units / 2, cost // 2, False)]
    ts = trades if trades is not None else [T(symbol, "2024-01-01", "buy", units / 2, cost // 2),
                                            T(symbol, "2024-03-01", "buy", units / 2, cost // 2)]
    return brokers.FundPlan(symbol, "Fund", ts, lots, units, cost, value, [])


def _save(conn, plan, choices=None, on="2026-12-21"):
    choices = choices if choices is not None else {plan.symbol: {"bucket": "long_term", "owner": "joint"}}
    return brokers.save_import(conn, "Alex", "excellence", [plan], choices, on)


def test_save_creates_fund_with_trades(conn):
    plan = _plan()
    plan.lots.insert(0, brokers.Lot("2023-12-31", 10, 5_000, True))
    plan.units, plan.cost = 110, 155_000
    out = _save(conn, plan, {"1183441": {"bucket": "ira", "owner": "Alex"}})
    assert out == {"funds": 1, "trades": 3, "created": 1}
    a = conn.execute("SELECT * FROM accounts").fetchone()
    assert (a["name"], a["symbol"], a["price_source"], a["institution"], a["bucket"], a["portfolio"], a["owner"]) == \
        ("Fund", "1183441", "maya", "Excellence", "long_term", "ira", "Alex")
    assert (a["shares"], a["invested"], a["tracked_units"], a["tracked_basis"]) == (110, 155_000, 110, 155_000)
    assert a["invested_date"] == a["tracked_since"] and "2023-12-31" < a["invested_date"] < "2024-03-01"
    assert conn.execute("SELECT COUNT(*) FROM trades WHERE estimated = 1").fetchone()[0] == 1
    s = conn.execute("SELECT date, balance, kind FROM snapshots").fetchall()
    assert [tuple(r) for r in s] == [("2026-12-21", 200_000, "entered")]


def test_save_matches_existing_fund(conn):
    conn.execute("INSERT INTO accounts (name, bucket, symbol, shares, invested) VALUES ('Mine','long_term','1183441.TA',5,100)")
    out = _save(conn, _plan())
    assert out["created"] == 0
    rows = conn.execute("SELECT name, shares, invested FROM accounts").fetchall()
    assert [tuple(r) for r in rows] == [("Mine", 100, 150_000)]


def test_save_twice_is_idempotent(conn):
    twin = [T("1183441", "2024-01-01", "buy", 5, 100)] * 2
    plan = _plan(trades=twin)
    assert _save(conn, plan)["trades"] == 2
    assert _save(conn, plan)["trades"] == 0
    assert conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0] == 1


def test_save_unticked_fund_untouched(conn):
    assert _save(conn, _plan(), {}) == {"funds": 0, "trades": 0, "created": 0}
    assert conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 0


def test_save_audit_has_counts_only(conn):
    import json
    _save(conn, _plan())
    row = conn.execute("SELECT detail FROM audit_log WHERE action = 'broker_imported'").fetchone()
    assert json.loads(row["detail"]) == {"broker": "excellence", "funds": 1, "trades": 2}


def test_gain_uses_imported_cost(conn):
    from app import gains, tax
    _save(conn, _plan())
    a = conn.execute("SELECT * FROM accounts").fetchone()
    g = gains.of(200_000, a)
    assert g["basis"] == 150_000 and g["gain"] == 50_000
    assert tax.fund_tax(conn, a, 200_000, "2026-12-21")["cost"] == 150_000


@pytest.mark.parametrize("bad", ["inf", "nan", "1e999"])
def test_non_finite_numbers_are_a_friendly_error(bad):
    row = BUY[:5] + [bad] + BUY[6:]
    with pytest.raises(BrokerFileError):
        brokers.parse_transactions(tx_rows(row), "excellence")
    hrow = ["X", "1186063", "28,420", bad, "24,157", "24,157", "0", "0", "22,073.32"]
    with pytest.raises(BrokerFileError):
        brokers.parse_holdings(TITLES + [HOLD_HEAD, hrow], "excellence")


def test_impossible_date_is_a_friendly_error():
    row = BUY[:3] + ["31/02/2026", "31/02/2026"] + BUY[5:]
    with pytest.raises(BrokerFileError):
        brokers.parse_transactions(tx_rows(row), "excellence")


def test_save_fully_sold_fund_zeroes_existing(conn):
    conn.execute("INSERT INTO accounts (name, bucket, symbol, shares, invested, tracked_units, tracked_basis, tracked_since, "
                 "invested_date) VALUES ('Mine','long_term','1183441',5,100,5,100,'2024-01-01','2024-01-01')")
    plan = brokers.FundPlan("1183441", "Fund", [T("1183441", "2024-01-01", "buy", 5, 100),
                                                T("1183441", "2024-02-01", "sell", 5, 120)], [], 0, 0, 0, [])
    _save(conn, plan)
    a = conn.execute("SELECT shares, invested, tracked_units, tracked_basis FROM accounts").fetchone()
    assert tuple(a) == (0, 0, 0, 0)


def test_reimport_with_other_first_date_keeps_one_estimated_lot(conn):
    def plan(day):
        p = _plan()
        p.lots.insert(0, brokers.Lot(day, 10, 5_000, True))
        return p
    _save(conn, plan("2023-12-31"))
    _save(conn, plan("2020-01-01"))
    rows = conn.execute("SELECT date FROM trades WHERE estimated = 1").fetchall()
    assert [r["date"] for r in rows] == ["2020-01-01"]


def _cash_row(action, amount, symbol="1"):
    return ["Y", symbol, action, "01/10/2026", "01/10/2026", "", "", "", "", "", "", amount, amount, ""]


def _buy(amount, fee, units="1"):
    return ["F", "1159094", "ק/רצף", "12/10/2026", "12/10/2026", units, "1", "1", "0", "0", "0", amount, amount, fee]


def test_cash_from_transactions():
    rows = tx_rows(_cash_row("העברה", "20,000"), _buy("10,650", "7.46"), _buy("2,993.98", "3"), _buy("6,617.10", "4.63"),
                   _cash_row("ד.טפול", "-15"), _cash_row("ריבית", "0.44"), _cash_row("ק/רצף", "3.75", "9993983"))
    cash = brokers.parse_transactions(rows, "excellence")[3]
    assert cash == 2_000_000 - (1_065_000 + 746) - (299_398 + 300) - (661_710 + 463) - 1_500 + 44 + 375


def test_cash_sell_adds_back():
    sell = _buy("1,000", "2")
    sell[2] = "מ/רצף"
    assert brokers.parse_transactions(tx_rows(sell), "excellence")[3] == 100_000 - 200


def test_save_cash_account_once(conn):
    def save(cash):
        return brokers.save_import(conn, "Alex", "excellence", [], {}, "2026-12-21", cash=cash, cash_bucket="emergency",
                                   owner="Alex")
    save(50_000)
    save(50_000)
    save(60_000)
    (a,) = conn.execute("SELECT * FROM accounts").fetchall()
    assert (a["name"], a["institution"], a["bucket"], a["owner"], a["price_source"], a["exposure_market"],
            a["exposure_currency"]) == ("Excellence cash", "Excellence", "emergency", "Alex", "", "cash", "ILS")
    assert [r["balance"] for r in conn.execute("SELECT balance FROM snapshots ORDER BY id")] == [50_000, 60_000]


PS_HEAD = ["Name", "Symbol", "Action type", "Total value", "Commission", "Currency", "Date"]


def ps_row(action, total, symbol="ABC", currency="USD", day="03/03/2025", fee="-2"):
    return ["Fund " + symbol, symbol, action, total, fee, currency, day]


def test_parse_psagot_every_row_kind():
    rows = [PS_HEAD, ps_row("Buy", "-1,000"), ps_row("Sell", "300", "1234567", "ILS", "04/03/2025"),
            ps_row("Dividend", "5"), ps_row("A benefit is received", "0", fee="0"),
            ["התקבל מח.בסניף", "", "התקבל מח.בסניף", "100", "0"]]
    trades, skipped, first, cash = brokers.parse_transactions(rows, "psagot")
    assert trades == [brokers.Trade("ABC", "Fund ABC", "2025-03-03", "buy", None, 100_000, 200, "USD"),
                      brokers.Trade("1234567", "Fund 1234567", "2025-03-04", "sell", None, 30_000, 200, "ILS")]
    assert skipped == {"Dividend": 1, "A benefit is received": 1, "התקבל מח.בסניף": 1}
    assert (first, cash) == ("2025-03-03", None)
    with pytest.raises(BrokerFileError):
        brokers.parse_holdings(rows, "psagot")


def test_estimate_units_whole_cached_and_flagged():
    calls = []

    def price(source, symbol, day):
        calls.append((source, symbol, day))
        if symbol == "GONE":
            raise brokers.sources.SourceError("none")
        return ("ILS" if source == "maya" else "USD"), 99.9, None, None

    rows = [PS_HEAD, ps_row("Buy", "-1,000"), ps_row("Buy", "-500"), ps_row("Buy", "-200", "1234567", "ILS"),
            ps_row("Buy", "-200", "GONE"), ps_row("Buy", "-200", "ODD", "ILS")]
    trades = brokers.parse_transactions(rows, "psagot")[0]
    brokers.estimate_units(trades, price)
    assert [t.units for t in trades] == [10, 5, 2, None, None]  # the last: price in another currency
    assert calls[:2] == [("yahoo", "ABC", "2025-03-03"), ("maya", "1234567", "2025-03-03")] and len(calls) == 4
    plans = {p.symbol: p for p in brokers.combine(trades, None, "2025-03-03")}
    assert plans["ABC"].units == 15 and plans["ABC"].cost == 150_400 and not plans["ABC"].flags
    assert plans["GONE"].lots == [] and plans["GONE"].flags == ["no price found for 2025-03-03, try again later"]


def test_psagot_upload_saves_no_unpriced_or_unrated_fund(client, monkeypatch):
    def price(source, symbol, day):
        if symbol == "GONE":
            raise brokers.sources.SourceError("none")
        return "USD", 100.0, None, None

    monkeypatch.setattr(brokers.sources, "fetch_range_on", price)  # no rate: conftest blocks Bank of Israel
    data = make_xlsx([PS_HEAD, ps_row("Buy", "-1,000"), ps_row("Buy", "-200", "GONE")])
    page = client.post("/accounts/import", data={"broker": "psagot"}, files={"transactions": ("h.xlsx", data)})
    assert "no price found for 2025-03-03" in page.text
    assert "cash_take" not in page.text and "Sold: units" not in page.text
    client.post("/accounts/import/confirm", data={"take_ABC": "on", "take_GONE": "on"})
    assert client.db.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 0


@pytest.mark.parametrize("low,high,units,uncertain", [
    (99, 101, 10, False),   # one whole number fits: not the close's
    (50, 200, 9, False),    # several: the nearest to the close estimate
    (103, 104, 9, True),    # none: the close estimate, flagged
    (None, None, 9, False),
])
def test_estimate_units_by_the_days_range(low, high, units, uncertain):
    trades = brokers.parse_transactions([PS_HEAD, ps_row("Buy", "-1,000")], "psagot")[0]
    brokers.estimate_units(trades, lambda *a: ("USD", 108.0, low, high))
    assert (trades[0].units, trades[0].uncertain) == (units, uncertain)
    assert ("units uncertain for 2025-03-03" in brokers.combine(trades, None, None)[0].flags) == uncertain


def test_fetch_range_on_reads_low_and_high(monkeypatch):
    chart = {"chart": {"result": [{"meta": {"currency": "USD"}, "timestamp": [1740990600],  # 2025-03-03
                                   "indicators": {"quote": [{"close": [10.0], "low": [9.0], "high": [11.0]}]}}]}}
    monkeypatch.setattr(brokers.sources, "_get_json", lambda *a: chart)
    assert brokers.sources.fetch_range_on("yahoo", "ABC", "2025-03-03") == ("USD", 10.0, 9.0, 11.0)
    day = {"TradeDate": "03/03/2025", "CloseRate": 1000, "AdjustmentRate": 10, "LowRate": 900, "HighRate": 1100}
    monkeypatch.setattr(brokers.sources, "_get_json", lambda *a: {"Items": [day]})  # split 100 to 1
    assert brokers.sources.fetch_range_on("maya", "1234567", "2025-03-03") == \
        ("ILS", pytest.approx(0.1), pytest.approx(0.09), pytest.approx(0.11))


def test_psagot_usd_buy_saves_shekel_and_dollar_cost(client, monkeypatch):
    monkeypatch.setattr(brokers.sources, "fetch_range_on", lambda *a: ("USD", 100.0, None, None))
    monkeypatch.setattr(brokers.sources, "fetch_fx_on", lambda cur, day: {"2025-03-03": 3.0, "2025-04-03": 4.0}.get(day, 3.5))
    monkeypatch.setattr(brokers.sources, "fetch_price", lambda s: ("USD", [("2025-05-01", 200.0)]))
    data = make_xlsx([PS_HEAD, ps_row("Buy", "-1,000"), ps_row("Buy", "-500", day="03/04/2025")])
    page = client.post("/accounts/import", data={"broker": "psagot"}, files={"transactions": ("h.xlsx", data)})
    assert "$1,504.00" in page.text and "₪5,014" in page.text
    client.post("/accounts/import/confirm", data={"take_ABC": "on"})
    a = client.db.execute("SELECT * FROM accounts").fetchone()
    assert (a["price_source"], a["currency"], a["tax_method"], a["shares"]) == ("yahoo", "USD", "foreign_fx", 15)
    assert (a["invested"], a["invested_fx"], a["tracked_basis"]) == (501_400, 150_400, 501_400)
    assert a["tracked_fx"] == pytest.approx(501_400 / 150_400) and a["tracked_since"] == a["invested_date"]
    assert [tuple(r) for r in client.db.execute("SELECT amount, fee FROM trades ORDER BY date")] == \
        [(300_000, 600), (200_000, 800)]
    assert client.get(f"/accounts/{a['id']}/edit").status_code == 200


def test_set_total_newest_buy_takes_the_difference():
    buy = lambda day, units, amount: brokers.Trade("A", "A", day, "buy", units, amount, 0)
    ts = [buy("2025-01-01", 10, 1000), buy("2025-02-01", 5, 600)]
    held = lambda total, trades=ts: [(x.units, x.cost) for x in brokers.held_lots(brokers.set_total(trades, total))]
    assert held(17) == [(10, 1000), (7, 600)]
    assert held(8) == [(8, 1600)]  # the money paid stays
    assert held(0) == [] and [t.units for t in ts] == [10, 5]
    sold = [buy("2025-01-01", 4, 400), brokers.Trade("A", "A", "2025-02-01", "sell", 4, 400, 0)]
    assert held(1, sold) == [(1, 80)]


def psagot_upload(client, monkeypatch, latest):
    def day_price(source, symbol, day):
        if symbol == "GONE":
            raise brokers.sources.SourceError("none")
        return "USD", 100.0, None, None

    monkeypatch.setattr(brokers.sources, "fetch_range_on", day_price)
    monkeypatch.setattr(brokers.sources, "fetch_fx_on", lambda cur, day: 3.0)
    monkeypatch.setattr(brokers.sources, "fetch_price", latest)
    data = make_xlsx([PS_HEAD, ps_row("Buy", "-1,000"), ps_row("Buy", "-200", "GONE")])
    return client.post("/accounts/import", data={"broker": "psagot"}, files={"transactions": ("h.xlsx", data)})


def test_psagot_typed_units_and_balance(client, monkeypatch):
    page = psagot_upload(client, monkeypatch, lambda s: ("USD", [("2025-05-01", 200.0)]))
    assert 'name="units_ABC" value="10"' in page.text and 'name="units_GONE" value=""' in page.text
    for bad in ("-1", "nan", "inf", "x", ""):
        r = client.post("/accounts/import/confirm", data={"take_ABC": "on", "units_ABC": bad})
        assert "Type the units as a number" in r.text
    assert client.db.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 0
    client.post("/accounts/import/confirm",
                data={"take_ABC": "on", "units_ABC": "12", "take_GONE": "on", "units_GONE": "4"})
    rows = client.db.execute("SELECT a.shares, a.invested_fx, s.balance FROM accounts a "
                             "JOIN snapshots s ON s.account_id = a.id ORDER BY a.symbol").fetchall()
    assert [tuple(r) for r in rows] == [(12, 100_200, 720_000), (4, 20_200, 240_000)]


def test_psagot_no_latest_price_saves_no_balance_and_says_so(client, monkeypatch):
    def down(symbol):
        raise brokers.sources.SourceError("none")

    psagot_upload(client, monkeypatch, down)
    r = client.post("/accounts/import/confirm", data={"take_ABC": "on", "units_ABC": "10"})
    assert "No current price was found" in r.text
    assert client.db.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 1
    assert client.db.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0] == 0


@pytest.mark.parametrize("units", ["12", "8"])
def test_psagot_correction_reaches_trades_and_survives_reimport(client, monkeypatch, units):
    latest = lambda s: ("USD", [("2025-05-01", 200.0)])
    stored = lambda: [r[0] for r in client.db.execute("SELECT units FROM trades ORDER BY id")]
    psagot_upload(client, monkeypatch, latest)
    client.post("/accounts/import/confirm", data={"take_ABC": "on", "units_ABC": units})
    assert stored() == [float(units)]
    page = psagot_upload(client, monkeypatch, latest)  # same file again: the correction is prefilled
    assert f'name="units_ABC" value="{units}"' in page.text
    client.post("/accounts/import/confirm", data={"take_ABC": "on", "units_ABC": units})
    assert stored() == [float(units)]
    assert client.db.execute("SELECT shares FROM accounts").fetchone()[0] == float(units)
    psagot_upload(client, monkeypatch, latest)
    client.post("/accounts/import/confirm", data={"take_ABC": "on", "units_ABC": "11"})  # corrected again
    assert stored() == [11.0]


def test_psagot_matches_only_psagot_or_no_institution(conn):
    add = "INSERT INTO accounts (name, bucket, symbol, institution) VALUES (?, 'long_term', 'ABC', ?)"
    conn.execute(add, ("Other", "Excellence"))
    assert brokers.match_account(conn, "ABC", "Other", "psagot") is None
    assert brokers.match_account(conn, "ABC", "Other", "excellence")["name"] == "Other"
    conn.execute(add, ("Typed", ""))
    assert brokers.match_account(conn, "ABC", "x", "psagot")["name"] == "Typed"


def test_psagot_keeps_a_trade_identical_to_another_brokers(client, monkeypatch):
    client.db.execute("INSERT INTO accounts (name, bucket, symbol) VALUES ('Mine', 'long_term', 'ABC')")
    client.db.execute("INSERT INTO trades (account_id, date, action, units, amount, fee, estimated, source, created_at) "
                      "VALUES (1, '2025-03-03', 'buy', 7, 300000, 600, 0, 'excellence', 'x')")
    client.db.commit()
    psagot_upload(client, monkeypatch, lambda s: ("USD", [("2025-05-01", 200.0)]))
    client.post("/accounts/import/confirm", data={"take_ABC": "on", "units_ABC": "10"})
    assert [tuple(r) for r in client.db.execute("SELECT source, units FROM trades ORDER BY id")] == \
        [("excellence", 7), ("psagot", 10)]


def test_psagot_unpriced_match_is_still_shown(client, monkeypatch):
    client.db.execute("INSERT INTO accounts (name, bucket, symbol, shares) VALUES ('Mine', 'long_term', 'GONE', 7)")
    client.db.commit()
    page = psagot_upload(client, monkeypatch, lambda s: ("USD", [("2025-05-01", 200.0)]))
    assert "Matches your fund <bdi>Mine</bdi>. Units: 7." in plain(page.text)
    assert "worked out from the units and the latest price" in page.text


def test_psagot_missing_rate_says_try_later(client, monkeypatch):
    monkeypatch.setattr(brokers.sources, "fetch_range_on", lambda *a: ("USD", 100.0, None, None))
    data = make_xlsx([PS_HEAD, ps_row("Buy", "-1,000")])
    page = client.post("/accounts/import", data={"broker": "psagot"}, files={"transactions": ("h.xlsx", data)})
    assert "Try again later" in page.text and "Add it by hand" not in page.text


def test_stored_trades_are_not_looked_up_again(client, monkeypatch):
    psagot_upload(client, monkeypatch, lambda s: ("USD", [("2025-05-01", 200.0)]))
    client.post("/accounts/import/confirm", data={"take_ABC": "on", "units_ABC": "10"})
    asked = []
    monkeypatch.setattr(brokers.sources, "fetch_range_on",
                        lambda source, symbol, day: asked.append(symbol) or ("USD", 100.0, None, None))
    data = make_xlsx([PS_HEAD, ps_row("Buy", "-1,000")])
    client.post("/accounts/import", data={"broker": "psagot"}, files={"transactions": ("h.xlsx", data)})
    assert asked == []


def test_split_units_fills_only_the_unpriced_buy():
    buy = lambda day, units: brokers.Trade("A", "A", day, "buy", units, 1000, 0)
    plan = brokers.combine([buy("2025-01-01", 4), buy("2025-02-01", None)], None, None)[0]
    assert [t.units for t in brokers.split_units(plan, 10).trades] == [4, 6]
    assert [t.units for t in brokers.split_units(plan, 3).trades] == [1.5, 1.5]


def test_limited_lookups_give_up_on_a_dead_host_and_after_the_deadline(monkeypatch):
    calls = []

    def urlopen(req, timeout):
        calls.append(timeout)
        raise TimeoutError("slow")

    monkeypatch.setattr(brokers.sources.urllib.request, "urlopen", urlopen)
    fetch = brokers.sources._fetch
    with brokers.sources.limited(brokers.sources.Budget()):
        for url in ("https://a.test/1", "https://a.test/2", "https://b.test/1"):
            with pytest.raises(brokers.sources.SourceError):
                fetch(url)
    assert calls == [8, 8]
    with brokers.sources.limited(brokers.sources.Budget(total=0)):
        with pytest.raises(brokers.sources.SourceError):
            fetch("https://c.test/")
    assert len(calls) == 2


def test_upload_lookups_run_without_the_lock(client, monkeypatch):
    held = []
    monkeypatch.setattr(brokers.sources, "fetch_range_on",
                        lambda *a: held.append(client.app.state.lock.locked()) or ("USD", 100.0, None, None))
    data = make_xlsx([PS_HEAD, ps_row("Buy", "-1,000")])
    client.post("/accounts/import", data={"broker": "psagot"}, files={"transactions": ("h.xlsx", data)})
    assert held == [False] and not client.app.state.lock.locked()


@pytest.mark.parametrize("broker", ["excellence", "psagot"])
@pytest.mark.parametrize("mode", ["server", "phone", "phone without prices"])
@pytest.mark.parametrize("symbol,currency,source", [("1183441", "ILS", "maya"), ("ABC", "USD", "yahoo")])
def test_fund_matched_by_name_without_a_symbol_follows_the_files_price(conn, monkeypatch, broker, mode, symbol, currency, source):
    from app import sources
    if mode != "server":
        monkeypatch.setenv("FD_LOCAL", "1")
        monkeypatch.setenv("FD_PRICES", "1" if mode == "phone" else "")
    monkeypatch.setattr(sources, "fetch_maya", lambda s: ("ILS", [("2026-12-21", 10.0)]))
    monkeypatch.setattr(sources, "fetch_price", lambda s: ("USD", [("2026-12-21", 10.0)]))
    monkeypatch.setattr(sources, "fetch_fx_on", lambda c, d: 3.0)
    conn.execute("INSERT INTO accounts (name, bucket) VALUES ('Fund', 'long_term')")
    trade = brokers.Trade(symbol, "Fund", "2024-01-01", "buy", 10.0, 1_000, 0, currency)
    trade.rate = 1 if currency == "ILS" else 3.0
    (plan,) = brokers.combine([trade], None, "2024-01-01")
    brokers.save_import(conn, "Alex", broker, [plan], {symbol: {"bucket": "long_term", "owner": "joint"}}, "2026-12-21")
    a = conn.execute("SELECT * FROM accounts").fetchone()
    got = (a["symbol"], a["price_source"], a["currency"], a["tax_method"], a["shares"], a["invested_fx"])
    if mode == "phone without prices":
        assert got == ("", "", "ILS", "", None, None)
    elif currency == "ILS":
        assert got == (symbol, source, "ILS", "", 10, None)
    else:
        assert got == (symbol, source, "USD", "foreign_fx", 10, 1_000)


def test_fund_matched_by_name_keeps_its_own_symbol(conn):
    conn.execute("INSERT INTO accounts (name, bucket, price_source, symbol) VALUES ('Fund', 'long_term', 'yahoo', 'VOO')")
    _save(conn, _plan())
    assert tuple(conn.execute("SELECT symbol, price_source FROM accounts").fetchone()) == ("VOO", "yahoo")
