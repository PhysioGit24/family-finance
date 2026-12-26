"""The trading layout: today's map, the Funds tab, a fund's chart with its buys, the session's confirm step."""
from datetime import date, timedelta

from app import portfolio as pm
from app.charts import band_chart, sparkline, treemap
from conftest import plain
from test_ticking_purchases import _approve, _load

TODAY = date.today().isoformat()
YESTERDAY = (date.today() - timedelta(days=1)).isoformat()


def test_treemap_tiles_fill_the_box_in_proportion():
    tiles = treemap([50, 30, 10, 5, 5], 358, 240)
    assert len(tiles) == 5
    assert abs(sum(w * h for _, _, w, h in tiles) - 358 * 240) < 5
    assert abs(tiles[0][2] * tiles[0][3] / (358 * 240) - 0.5) < 0.01  # the largest is half the box
    assert all(x >= 0 and y >= 0 and x + w <= 358.1 and y + h <= 240.1 for x, y, w, h in tiles)


def test_sparkline_and_buy_marks():
    assert sparkline([1.0]) is None
    assert sparkline([1.0, 2.0]) == "0.0,13.0 56.0,1.0"
    chart = band_chart({"Price": [("2026-01-01", 100), ("2026-02-01", 110), ("2026-03-01", 120)]},
                       marks=("2025-12-01", "2026-02-15"))
    assert chart["marks"] == [chart["series"][0]["dots"][1]]  # a buy before the line starts isn't drawn
    assert chart["left"] == 100  # the ₪ scale sits on the left


def _account(db, name, bucket, portfolio="", symbol="", balance=0):
    acc = db.execute("INSERT INTO accounts (name, bucket, portfolio, price_source, symbol) VALUES (?, ?, ?, ?, ?)",
                     (name, bucket, portfolio, "yahoo" if symbol else "", symbol)).lastrowid
    db.execute("INSERT INTO snapshots (account_id, date, balance, kind, created_at) VALUES (?, ?, ?, 'entered', 'x')",
               (acc, TODAY, balance))
    return acc


def test_map_filters_put_ira_with_hishtalmut_and_leave_pension_out_of_all(conn):
    _account(conn, "Long", "long_term", symbol="LNG", balance=600_00)
    _account(conn, "IRA", "long_term", portfolio="ira", balance=300_00)
    _account(conn, "Hish", "hishtalmut", balance=100_00)
    _account(conn, "Pension", "pension", balance=900_00)
    conn.executemany("INSERT INTO market_data VALUES ('yahoo', 'LNG', ?, 'price', ?, 'ILS', 'x')", [(YESTERDAY, 100.0), (TODAY, 102.0)])
    names = lambda key: [m["fund"].name for m in pm.map_funds(conn, key)]
    assert names("all") == ["Long", "IRA", "Hish"]
    assert names("hishtalmut_ira") == ["IRA", "Hish"] and names("pension") == ["Pension"]
    long = pm.map_funds(conn, "long_term")[0]
    assert round(long["change"], 2) == 2.0 and long["share"] == 100 and long["spark"] == [100.0, 102.0]


def test_overview_map_and_funds_tab(client):
    db = client.db
    _account(db, "Long fund", "long_term", symbol="LNG", balance=750_00)
    _account(db, "Cash", "short_term", balance=250_00)
    db.executemany("INSERT INTO market_data VALUES ('yahoo', 'LNG', ?, 'price', ?, 'ILS', 'x')", [(YESTERDAY, 100.0), (TODAY, 99.5)])
    db.execute("UPDATE accounts SET target_pct = 50 WHERE name = 'Long fund'")
    db.commit()
    assert "treemap" not in client.get("/").text  # the map lives on Funds now
    tree = client.get("/funds").text.split('id="map"')[1]
    assert 'class="down2"' in tree and "75%" in tree and 'href="/accounts/1/edit"' in tree
    assert "▼ 0.5%" in tree
    funds = plain(client.get("/funds").text)
    assert "₪1,000" in funds and "−0.50%" in funds
    assert 'title="Outside the ±10% band"' in funds  # 100% of its bucket against a 50% target
    assert ">Cash<" not in plain(client.get("/funds?g=long_term").text)


def test_fund_page_rings_its_buys_and_lists_them(client):
    ids = _load(client.db)
    _approve(client, "2026-10")
    t = client.db.execute("SELECT * FROM transfers WHERE account_id IS NOT NULL ORDER BY id LIMIT 1").fetchone()
    number = client.db.execute("SELECT symbol FROM accounts WHERE id = ?", (t["account_id"],)).fetchone()[0]
    client.db.execute("INSERT INTO market_data VALUES ('maya', ?, ?, 'price', 100, 'ILS', 'x')", (number, YESTERDAY))
    client.db.commit()
    client.post(f"/transfers/{t['id']}", data={"done": "1", "units": "4"})
    page = client.get(f"/accounts/{t['account_id']}/edit").text
    assert 'class="ring"' in page and "History" in page and "Buy 4" in page
    assert 'class="ring"' not in client.get(f"/accounts/{next(i for i in ids.values() if i != t['account_id'])}/edit").text


def test_session_hides_the_tabs_and_confirms_before_approving(client):
    _load(client.db)
    month = date.today().strftime("%Y-%m")
    client.post(f"/session/{month}/plan", data={"savings_amount": "5000", "alloc_long_term": "5000"})
    buy = client.get(f"/session/{month}?step=buy").text
    assert 'class="tabbar"' not in buy and 'data-copy="BUY ' in buy and " hidden " in buy  # the copy button needs JS
    approve = plain(client.get(f"/session/{month}?step=approve").text)
    assert "orders?" in approve and "orders · ₪5,000" in approve and ">Cancel<" in approve
    assert 'class="tabbar"' in client.get("/").text


def test_fund_page_slides_in_once_and_swipes_back(client):
    ids = _load(client.db)
    acc = next(iter(ids.values()))
    page = client.get(f"/accounts/{acc}/edit").text
    assert 'class="narrow-page swipe-back slide-in"' in page
    assert '<script src="/static/swipe-back.js"></script>' in page and 'class="back-link"' in page
    for query in ("saved=1", "range=1y"):  # a reload after a save or a range change doesn't slide again
        assert 'class="narrow-page swipe-back"' in client.get(f"/accounts/{acc}/edit?{query}").text
    assert client.get("/static/swipe-back.js").status_code == 200


def test_confirm_is_a_sheet_over_the_buy_step(client):
    _load(client.db)
    month = date.today().strftime("%Y-%m")
    client.post(f"/session/{month}/plan", data={"savings_amount": "5000", "alloc_long_term": "5000"})
    page = client.get(f"/session/{month}?step=approve").text
    assert "<div inert>" in page and "Copy for broker" in page  # the buy step stays behind, out of reach
    assert 'role="dialog" aria-modal="true"' in page and '<script src="/static/sheet.js"></script>' in page
    for cls in ('sheet-backdrop', 'back sheet-cancel'):  # both close it without JS
        assert f'class="{cls}" href="/session/{month}?step=buy"' in page
    assert "<div inert>" not in client.get(f"/session/{month}?step=buy").text
    assert client.get("/static/sheet.js").status_code == 200


def test_confirming_one_order_is_singular(client):
    _load(client.db)
    client.db.execute("UPDATE accounts SET active = 0 WHERE symbol != '1000002'")  # one fund, so one order
    client.db.commit()
    month = date.today().strftime("%Y-%m")
    client.post(f"/session/{month}/plan", data={"savings_amount": "5000", "alloc_long_term": "5000"})
    page = plain(client.get(f"/session/{month}?step=approve").text)
    assert "Approve 1 order?" in page and "Approve 1 order · ₪5,000" in page
    client.users["Alex"]["language"] = "he"  # the test sign-in skips the database
    page = plain(client.get(f"/session/{month}?step=approve").text)
    assert "לאשר פקודה אחת?" in page and "אישור פקודה אחת · " in page


def test_map_labels_say_what_a_fund_invests_in():
    from app.makeup import short_label
    funds = {
        "5137740": "קסם אקטיב כספית שקלית", "5140918": "אלטשולר שחם כספית ניהול נזילות", "5117700": "איילון (00) כספית",
        "1183441": "Invesco S&P 500 UCITS ETF", "1186063": "Invesco NASDAQ-100 Swap UCITS ETF Acc",
        "1185164": "Invesco MSCI World", "1159235": "iShares MSCI ACWI UCITS ETF", "1159094": "iShares Core MSCI Europe UCITS ETF EUR",
        "IVOV": "Vanguard S&P Mid-Cap 400 Value Index Fund ETF Shares", "TQQQ": "ProShares UltraPro QQQ",
        "1146166": "תלגוב-שקלי 2-ETF קסם", "SGOL": "abrdn Physical Gold Shares ETF", "IBIT": "iShares Bitcoin Trust ETF",
        "MSFT": "Microsoft Corporation", "SOXQ": "Invesco PHLX Semiconductor ETF",
        "TSM": "Taiwan Semiconductor Manufacturing Company Limited", "": "Free cash", "1234567": "Some fund nobody knows",
    }
    got = {s: short_label({"symbol": s, "name": n, "exposure_index": "", "track": "", "exposure_market": ""}) for s, n in funds.items()}
    assert got == {
        "5137740": ("Money market", "קסם"), "5140918": ("Money market", "אלטשולר"), "5117700": ("Money market", "איילון"),
        "1183441": ("S&P 500", ""), "1186063": ("Nasdaq 100", ""), "1185164": ("MSCI World", ""), "1159235": ("ACWI", ""),
        "1159094": ("Europe", ""), "IVOV": ("S&P 400 Value", ""), "TQQQ": ("Nasdaq 100 ×3", ""), "1146166": ("Israeli bonds", ""),
        "SGOL": ("Gold", ""), "IBIT": ("Bitcoin", ""), "MSFT": ("MSFT", ""), "SOXQ": ("Semiconductors", ""), "TSM": ("TSM", ""),
        "": ("Cash", ""), "1234567": ("Some fund nobody knows", ""),  # a number says nothing, so the name
    }


def test_a_tile_label_fits_or_is_left_out_never_cut():
    from app.charts import tile_label
    assert tile_label("S&P 500", 200, 100) == (13, ["S&P 500"])
    assert tile_label("S&P 400 Value", 70, 60) == (13, ["S&P 400", "Value"])  # wrapped when one line is too wide
    assert tile_label("Money market אלטשולר", 100, 100) == (13, ["Money market", "אלטשולר"])
    assert tile_label("Semiconductors", 40, 60) is None  # one long word: nothing rather than "Sem…"
    assert tile_label("S&P 400 Value", 70, 45) is None  # two lines and the day's change under them don't fit
    assert tile_label("Gold", 60, 18) is None  # too short for a line of text


def test_tiny_tiles_become_one_more_tile_and_labels_are_short(client):
    db = client.db
    _account(db, "Invesco S&P 500 UCITS ETF", "long_term", balance=9_000_00)
    for i in range(3):
        _account(db, f"Tiny {i}", "long_term", balance=5_00)
    db.commit()
    tree = client.get("/funds").text.split('id="map"')[1]
    assert ">S&amp;P 500</bdi>" in tree and ">Invesco" not in tree  # the full name is only the screen reader's
    assert tree.split("<svg")[1].split("</svg>")[0].count("<a href=") == 2 and 'href="/funds?g=all" aria-label="+3 more' in tree
