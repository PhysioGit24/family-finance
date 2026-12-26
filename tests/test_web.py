import json
import re
import pytest
import sqlite3
import time
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path
from conftest import plain, row_id
def test_requires_sign_in(tmp_path, monkeypatch):
    monkeypatch.setenv("FD_DB_PATH", str(tmp_path / "x.db"))
    from fastapi.testclient import TestClient
    from app import main
    tc = TestClient(main.create_app(), follow_redirects=False)
    for path in ["/", "/session", "/log", "/accounts", "/audit"]:
        r = tc.get(path)
        assert r.status_code == 303 and r.headers["location"] == "/login", path
    assert tc.get("/login").status_code == 200


def test_security_headers_and_origin_check(client):
    r = client.get("/login")
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["x-frame-options"] == "DENY"
    r = client.post("/settings", data={"monthly_expenses": "1"}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403


def test_full_monthly_session(client):
    client.post("/settings", data={"monthly_expenses": "12000", "emergency_months_min": "3", "emergency_months_max": "4"})
    client.post("/accounts", data={"name": "Emergency savings", "bucket": "emergency"})
    client.post("/accounts", data={"name": "Example S&P 500", "bucket": "hishtalmut", "track": "S&P 500"})
    r = client.get("/retirement")
    assert r.status_code == 200 and "Example S&amp;P 500" in r.text

    # Balances are updated from the Accounts page, not inside the monthly session.
    client.post(f"/session/{date.today():%Y-%m}/balances", data={f"acc_{row_id(client.db, 'accounts', 1)}": "30,000", f"acc_{row_id(client.db, 'accounts', 2)}": "150000"})
    r = client.get("/session/2026-10?step=amount")
    assert "below your 3-month minimum" in r.text

    # Blank long-term field: the remainder goes to long-term savings by default.
    r = client.post("/session/2026-10/plan", data={"savings_amount": "8000", "alloc_short_term": "6000", "alloc_long_term": "", "notes": "Top up short-term"}, follow_redirects=False)
    assert r.status_code == 303 and "error" not in r.headers["location"]

    client.approve("2026-10")
    r = client.get("/session/2026-10")
    assert "This month is locked" in r.text
    assert "Move to Short-term savings" in r.text and "₪6,000" in r.text
    assert "Invest in Long-term savings" in r.text and "₪2,000" in r.text

    r = client.post("/session/2026-10/plan", data={"savings_amount": "1"})
    assert r.status_code == 409

    log = client.get("/log").text
    assert "Top up short-term" in log and "approved by Alex on" in log

    overview = client.get("/").text
    assert "₪30,000" in overview  # ours to use: the hishtalmut has no opening date, so it counts as locked


def test_invite_flow(conn):
    from app import auth
    code = auth.create_invite(conn, "Alex")
    assert auth._valid_invite(conn, code)
    assert auth._valid_invite(conn, "wrong") is None
    auth.create_invite(conn, "Partner")
    conn.execute("INSERT INTO users (name, created_at) VALUES ('Alex','x'), ('Partner','x')")
    import pytest
    with pytest.raises(ValueError):
        auth.create_invite(conn, "Third")
    assert auth.create_invite(conn, "Alex")  # backup passkey for an existing person is allowed


def test_the_app_can_have_another_name(client, monkeypatch, tmp_path):
    assert client.get("/manifest.json").json()["name"] == "Alloc"
    monkeypatch.setenv("FD_APP_NAME", "Our <Savings>")
    from fastapi.testclient import TestClient
    from app import main
    other = TestClient(main.create_app())
    assert other.get("/manifest.json").json()["name"] == "Our <Savings>"
    page = other.get("/login").text.replace("PhysioGit24/Alloc", "")  # the repo link is not the app name
    assert "Our &lt;Savings&gt;" in page and "Alloc" not in page


def test_an_open_month_with_one_approval_can_be_approved_again(client):
    client.post("/session/2026-10/plan", data={"savings_amount": "8000"})
    _old_approval(client)
    r = client.get("/session/2026-10")  # lands on approve, with the button even for who approved before
    assert 'action="/session/2026-10/approve"' in r.text and "Waiting for" not in r.text
    client.approve("2026-10")
    assert "This month is locked" in client.get("/session/2026-10").text
    client.switch("Partner")  # an approve sheet left open on the other phone
    assert "This month is locked" in client.approve("2026-10").text


def _old_approval(client):
    client.db.execute("INSERT INTO approvals (session_id, user_id, approved_at) SELECT id, 1, 'x' FROM sessions")
    client.db.commit()


# ---- broker file import ------------------------------------------------------

def _import_files(extra_title="חשבון: 123-456789"):
    from test_brokers import HOLD_HEAD, TX_HEAD, make_xlsx
    titles = [["דוח"], [extra_title]]
    buy = lambda sym, name, units, amt: [name, sym, "ק/רצף", "12/10/2025", "12/10/2025", units, "100", "1", "0", "0", "0",
                                         amt, amt, "5"]
    tx = make_xlsx(titles + [TX_HEAD, buy("1159094", "Fund A", "30", "300"), buy("1183441", "Fund B", "10", "100")])
    hold = make_xlsx(titles + [HOLD_HEAD, ["Fund A", "1159094", "1,000", "40", "400", "400", "0", "0", "900"],
                               ["Fund B", "1183441", "1,100", "10", "110", "110", "0", "0", "1,000"]])
    return {"transactions": ("t.xlsx", tx), "holdings": ("h.xlsx", hold)}


def _import_upload(client, files=None):
    return client.post("/accounts/import", data={"broker": "excellence"}, files=files or _import_files(),
                       follow_redirects=False)


def test_import_flow(client):
    r = _import_upload(client)
    assert r.status_code == 303 and r.headers["location"] == "/accounts/import/preview"
    page = client.get("/accounts/import/preview").text
    assert "Fund A" in page and "Fund B" in page and "Estimated" in page
    assert client.db.execute("SELECT COUNT(*) FROM settings WHERE key LIKE 'broker_import:%'").fetchone()[0] == 1
    r = client.post("/accounts/import/confirm", data={"take_1159094": "on", "take_1183441": "on", "owner": "Alex",
                    "bucket_1159094": "ira"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/accounts")
    rows = client.db.execute("SELECT symbol, bucket, portfolio, owner FROM accounts ORDER BY symbol").fetchall()
    assert [tuple(x) for x in rows if x["symbol"] in ("1159094", "1183441")] == \
        [("1159094", "long_term", "ira", "Alex"), ("1183441", "long_term", "", "Alex")]
    assert client.db.execute("SELECT COUNT(*) FROM settings WHERE key LIKE 'broker_import:%'").fetchone()[0] == 0


def test_import_bad_file(client):
    r = _import_upload(client, {"transactions": ("t.xlsx", b"not a zip")})
    assert r.status_code == 303 and "_err=" in r.headers["location"]
    holdings_as_tx = {"transactions": _import_files()["holdings"]}
    r = _import_upload(client, holdings_as_tx)
    assert r.status_code == 303 and "transactions" in r.headers["location"]


def test_import_no_account_number_stored(client):
    _import_upload(client)
    client.get("/accounts/import/preview")
    client.post("/accounts/import/confirm", data={"take_1159094": "on"}, follow_redirects=False)
    for table in ("settings", "audit_log", "accounts", "trades"):
        dump = " ".join(str(tuple(r)) for r in client.db.execute(f"SELECT * FROM {table}"))
        assert "123-456789" not in dump and "456789" not in dump.replace("1159094", "")


def test_import_too_large(client):
    big = b"x" * (5 * 1024 * 1024 + 1)
    r = _import_upload(client, {"transactions": ("t.xlsx", big)})
    assert r.status_code == 303 and "5+MB" in r.headers["location"]


def test_import_bad_date_and_huge_upload_are_friendly(client):
    from test_brokers import TX_HEAD, make_xlsx
    row = ["A", "1159094", "ק/רצף", "31/02/2026", "31/02/2026", "1", "1", "1", "0", "0", "0", "1", "1", "0"]
    r = _import_upload(client, {"transactions": ("t.xlsx", make_xlsx([TX_HEAD, row]))})
    assert r.status_code == 303 and "_err=" in r.headers["location"]
    r = client.post("/accounts/import", data={"broker": "excellence"}, files=_import_files(),
                    headers={"Content-Length": str(20 * 1024 * 1024)}, follow_redirects=False)
    assert r.status_code == 303 and "5+MB" in r.headers["location"]

def test_audit_log_keeps_no_ip_and_no_plan_amount(tmp_path, monkeypatch):
    monkeypatch.setenv("FD_DB_PATH", str(tmp_path / "x.db"))
    monkeypatch.setenv("FD_SECRET_KEY", "k")
    from fastapi.testclient import TestClient
    from app import db, main
    tc = TestClient(main.create_app(), headers={"Origin": "http://testserver"})
    tc.post("/auth/login/options")
    assert tc.post("/auth/login/verify", content=b"junk").status_code == 400
    detail = db.connect().execute("SELECT detail FROM audit_log WHERE action = 'login_failed'").fetchone()["detail"]
    assert "testclient" not in detail and "127.0.0.1" not in detail and len(detail) > 10


def test_saving_a_plan_stores_no_amount_in_the_audit_log(client):
    client.post("/session/2026-10/plan", data={"savings_amount": "8123", "alloc_short_term": "6000"})
    rows = client.db.execute("SELECT detail FROM audit_log WHERE action = 'plan_saved'").fetchall()
    assert rows and not any("8123" in r["detail"] or "812300" in r["detail"] or "savings" in r["detail"] for r in rows)


def test_import_cash_is_shown_editable_and_saved(client):
    from test_brokers import TX_HEAD, make_xlsx
    deposit = ["Y", "1", "העברה", "01/10/2025", "01/10/2025", "", "", "", "", "", "", "1,000", "1,000", ""]
    buy = ["A", "1159094", "ק/רצף", "12/10/2025", "12/10/2025", "3", "1", "1", "0", "0", "0", "300", "300", "0"]
    _import_upload(client, {"transactions": ("t.xlsx", make_xlsx([TX_HEAD, deposit, buy]))})
    page = client.get("/accounts/import/preview").text
    assert "Free cash" in page and 'name="cash_amount" value="700"' in page
    client.post("/accounts/import/confirm", data={"take_1159094": "on", "cash_take": "on", "cash_amount": "650.50",
                "cash_bucket": "short_term", "owner": "Alex"}, follow_redirects=False)
    row = client.db.execute("SELECT a.bucket, s.balance FROM accounts a JOIN snapshots s ON s.account_id = a.id "
                            "WHERE a.name = 'Excellence cash'").fetchone()
    assert tuple(row) == ("short_term", 65_050)


def test_import_page_explains_how_to_export(client):
    page = client.get("/accounts/import").text
    assert "How to get the files" in page and "תנועות היסטוריות" in page and "יתרות מקוונות" in page
    client.users["Alex"]["language"] = "he"
    assert "איך משיגים את הקבצים" in client.get("/accounts/import").text


def test_per_month_headline_leaves_out_goals_that_cannot_be_reached(client):
    client.post("/goals", data={"name": "Trip", "bucket": "short_term", "target_amount": "1200",
                                "target_date": f"{date.today().year + 1}-{date.today():%m}-01"})
    client.post("/goals", data={"name": "Old", "bucket": "short_term", "target_amount": "99999999",
                                "target_date": "2020-01-01"})
    page = client.get("/goals").text
    headline = page.split("Your goals need</div>")[1].split("</div>")[0]
    assert "99,999,999" not in headline
    assert "1 goal can&#39;t be reached by its date." in page


def test_saving_a_goal_that_sets_another_back_asks_first(client):
    month = f"{date.today():%Y-%m}"
    client.post("/accounts", data={"name": "Short savings", "bucket": "short_term"})
    client.post(f"/session/{month}/balances", data={f"acc_{row_id(client.db, 'accounts', 1)}": "45000"})
    year = date.today().year
    client.post("/goals", data={"name": "Demo Holiday", "bucket": "short_term", "target_amount": "45000",
                                "target_date": f"{year + 2}-01-01"})
    car = {"name": "Car", "bucket": "short_term", "target_amount": "45000.50", "target_date": f"{year + 1}-01-01"}
    count = lambda: client.db.execute("SELECT COUNT(*) FROM goals").fetchone()[0]
    page = client.post("/goals", data=car)
    assert page.status_code == 200 and "Save anyway" in page.text and "away from Demo Holiday" in page.text
    assert 'value="45000.50"' in page.text and count() == 1
    client.post("/goals", data={**car, "confirm": "1"})
    assert count() == 2


def test_goal_rows_say_what_to_do(client):
    client.post("/goals", data={"name": "Old", "bucket": "short_term", "target_amount": "500",
                                "target_date": "2020-01-01"})
    assert "Date passed. Mark it done or pick a new date." in client.get("/goals").text


TOOK_OUT = "Took out \u2066₪4,321\u2069 from Emergency fund"  # money is direction-isolated


def test_withdrawal_saved_approved_and_locked(client):
    plan = "/session/2026-10/plan"
    client.post(plan, data={"savings_amount": "0", "next": "split"})
    _old_approval(client)
    bad = client.post(plan, data={"savings_amount": "0", "next": "split", "withdraw_amount": "0",
                                  "withdraw_bucket": "emergency"}, follow_redirects=False)
    assert "error" in bad.headers["location"]
    count = "SELECT COUNT(*) FROM approvals"
    assert client.db.execute(count).fetchone()[0] == 1
    data = {"savings_amount": "0", "next": "split", "withdraw_amount": "4,321", "withdraw_bucket": "emergency",
            "withdraw_note": "car"}
    client.post(plan, data=data)
    assert client.db.execute(count).fetchone()[0] == 0  # an old approval doesn't carry over to a changed plan
    assert TOOK_OUT in client.get("/session/2026-10?step=approve").text
    client.approve("2026-10")
    assert [tuple(r) for r in client.db.execute("SELECT bucket, amount, note FROM withdrawals")] == [("emergency", 432100, "car")]
    assert TOOK_OUT in client.get("/log").text
    assert not any("4321" in r[0] or "432100" in r[0] for r in client.db.execute("SELECT detail FROM audit_log"))
    for sql in ("INSERT INTO withdrawals (session_id, bucket, amount, created_at) SELECT id, 'long_term', 1, 'x' FROM sessions",
                "UPDATE withdrawals SET amount = 1", "DELETE FROM withdrawals"):
        with pytest.raises(sqlite3.IntegrityError, match="locked"):
            client.db.execute(sql)


def test_withdrawal_can_be_removed_from_a_draft(client):
    plan = "/session/2026-10/plan"
    client.post(plan, data={"savings_amount": "0", "withdraw_amount": "100", "withdraw_bucket": "emergency"})
    client.post(plan, data={"savings_amount": "0", "withdraw_amount": "200", "withdraw_bucket": "emergency"})
    assert [r[0] for r in client.db.execute("SELECT amount FROM withdrawals")] == [20000]
    client.post(plan, data={"savings_amount": "0", "withdraw_remove": "emergency"})
    assert not client.db.execute("SELECT 1 FROM withdrawals").fetchone()


def test_adding_a_withdrawal_keeps_a_custom_split(client):
    plan = "/session/2026-10/plan"
    client.post(plan, data={"savings_amount": "8000", "alloc_short_term": "6000"})
    client.post(plan, data={"savings_amount": "8000", "next": "split", "withdraw_amount": "100",
                            "withdraw_bucket": "emergency"})
    split = "SELECT bucket, amount FROM allocations ORDER BY bucket"
    assert [tuple(r) for r in client.db.execute(split)] == [("long_term", 200000), ("short_term", 600000)]
    client.post(plan, data={"savings_amount": "9000", "next": "split"})
    assert [tuple(r) for r in client.db.execute(split)] == [("long_term", 900000)]


def _past_months(client, amount):
    """Three approved months that each put `amount` agorot into long-term savings."""
    for month in ("2026-07", "2026-08", "2026-09"):
        s = client.db.execute("INSERT INTO sessions (month, savings_amount, created_at) VALUES (?, ?, 'x')",
                              (month, amount)).lastrowid
        client.db.execute("INSERT INTO allocations (session_id, bucket, amount) VALUES (?, 'long_term', ?)", (s, amount))
        client.db.execute("UPDATE sessions SET status = 'approved', approved_at = 'x' WHERE id = ?", (s,))
    client.db.commit()


def test_amount_step_prefills_the_recent_average_and_shows_context(client):
    _past_months(client, 500_000)
    client.db.execute("INSERT INTO goals (name, bucket, target_amount, target_date) "
                      "VALUES ('Trip', 'short_term', 1200000, '2099-01-01')")
    client.db.commit()
    page = client.get("/session/2026-10?step=amount").text
    assert 'value="5000"' in page
    assert "Your goals need \u2066₪" in page and "last month \u2066₪5,000" in page


@pytest.mark.parametrize("typed", ["-3000", "lots", ""])
def test_a_bad_amount_is_explained(client, typed):
    r = client.post("/session/2026-10/plan", data={"savings_amount": typed, "next": "split"})
    assert "step=amount" in str(r.url)
    assert "Type an amount such as 3,000. To record money taken out, use the toggle below." in r.text
    assert not client.db.execute("SELECT 1 FROM audit_log WHERE action = 'plan_saved'").fetchone()


def test_an_unusual_amount_asks_to_confirm(client):
    _past_months(client, 500_000)
    saved = "SELECT savings_amount FROM sessions WHERE month = '2026-10'"
    data = {"savings_amount": "999,999,999", "next": "split", "withdraw_amount": "100",
            "withdraw_bucket": "emergency", "withdraw_note": "car"}
    page = client.post("/session/2026-10/plan", data=data).text
    assert "more than usual" in page and "Did you mean" not in page  # ₪1,000,000 is unusual too
    typo = client.post("/session/2026-10/plan", data={**data, "savings_amount": "10,000,000"}).text
    assert "Did you mean \u2066₪10,000\u2069?" in typo
    assert 'name="confirmed"' in page and 'name="withdraw_note" value="car"' in page
    assert client.db.execute(saved).fetchone()[0] == 0  # nothing saved yet
    client.post("/session/2026-10/plan", data={**data, "confirmed": "1"})
    assert client.db.execute(saved).fetchone()[0] == 999_999_999_00
    assert client.db.execute("SELECT note FROM withdrawals").fetchone()[0] == "car"
    # The same amount again, and one within three times the average, go straight through.
    for amount in ("999,999,999", "15,000"):
        r = client.post("/session/2026-10/plan", data={"savings_amount": amount, "next": "split"})
        assert "more than usual" not in r.text


def test_more_than_the_total_savings_asks_to_confirm(client):
    client.post("/accounts", data={"name": "Cash", "bucket": "emergency"})
    client.post("/session/2026-10/balances", data={f"acc_{row_id(client.db, 'accounts', 1)}": "1,000"})
    r = client.post("/session/2026-10/plan", data={"savings_amount": "2,000", "next": "split"})
    assert "more than usual" in r.text


def test_a_zero_month_goes_straight_to_approval(client):
    copy = "Nothing to invest this month. That&#39;s fine, we&#39;ll note it."
    r = client.post("/session/2026-10/plan", data={"savings_amount": "0", "next": "split"})
    assert str(r.url).endswith("step=approve") and copy in r.text
    assert "Buy these this month" not in r.text
    assert 'class="back sheet-cancel" href="/session/2026-10?step=amount"' in r.text
    assert 'href="/session/2026-10?step=split"' not in r.text and 'href="/session/2026-10?step=buy"' not in r.text
    for url in ("/session/2026-10", "/session/2026-10?step=split", "/session/2026-10?step=buy"):
        assert copy in client.get(url).text
    assert 'value="0"' in client.get("/session/2026-10?step=amount").text
    client.approve("2026-10")
    assert "This month is locked" in client.get("/session/2026-10").text


def test_an_untouched_month_cannot_be_approved(client):
    page = client.get("/session/2026-10?step=approve").text
    assert 'action="/session/2026-10/approve"' not in page and "Nothing to invest" not in page
    assert 'href="/session/2026-10?step=approve"' not in page
    assert 'href="/session/2026-10?step=approve"' not in client.get("/session/2026-10?step=buy").text
    assert "Save the plan before approving." not in page
    assert "Save the plan before approving." in client.approve("2026-10").text
    assert not client.db.execute("SELECT 1 FROM sessions WHERE status = 'approved'").fetchone()


@pytest.mark.parametrize("change", [{"savings_amount": "9000"}, {"alloc_short_term": "100"},
                                    {"withdraw_amount": "5", "withdraw_bucket": "emergency"}])
def test_a_stale_approve_sheet_does_not_lock_the_new_plan(client, change):
    plan = "/session/2026-10/plan"
    client.post(plan, data={"savings_amount": "8000"})
    sheet = client.get("/session/2026-10?step=approve").text
    seen = re.search(r'name="plan" value="(\w+)"', sheet)[1]
    client.post(plan, data={"savings_amount": "8000", **change})
    r = client.post("/session/2026-10/approve", data={"plan": seen})
    assert "The plan changed since you opened it. Check it and approve again." in r.text
    assert 'role="dialog"' in r.text and "This month is locked" not in r.text
    assert "This month is locked" in client.approve("2026-10").text


def test_the_usual_amount_is_the_average_deposit_not_net_of_withdrawals(client):
    for month, out in (("2026-08", 900_000), ("2026-09", 0)):
        s = client.db.execute("INSERT INTO sessions (month, savings_amount, created_at) VALUES (?, 500000, 'x')",
                              (month,)).lastrowid
        client.db.execute("INSERT INTO allocations (session_id, bucket, amount) VALUES (?, 'long_term', 500000)", (s,))
        if out:
            client.db.execute("INSERT INTO withdrawals (session_id, bucket, amount, created_at) VALUES (?, 'long_term', ?, 'x')", (s, out))
        client.db.execute("UPDATE sessions SET status = 'approved', approved_at = 'x' WHERE id = ?", (s,))
    client.db.commit()
    assert 'value="5000"' in client.get("/session/2026-10?step=amount").text


def _liquidity_funds(client):
    """One fund of each kind of liquidity; returns the year the young Hishtalmut unlocks."""
    today = date.today()
    young = date(today.year - 1, 1, 1).isoformat()
    for name, bucket, portfolio, opened, balance in (
            ("Cash", "emergency", "", None, 1_000), ("Stocks", "long_term", "", None, 2_000),
            ("Own IRA", "long_term", "ira", None, 4_000), ("Young study fund", "hishtalmut", "", young, 8_000),
            ("Old study fund", "hishtalmut", "", "2010-01-01", 16_000), ("Pension", "pension", "", None, 32_000),
            ("Deposit", "short_term", "", None, 64_000)):
        acc = client.db.execute("INSERT INTO accounts (name, bucket, portfolio, opened_on) VALUES (?, ?, ?, ?)",
                                (name, bucket, portfolio, opened)).lastrowid
        client.db.execute("INSERT INTO snapshots (account_id, date, balance, kind, created_at) VALUES (?, ?, ?, 'entered', 'x')",
                          (acc, today.isoformat(), balance * 100))
    client.db.commit()
    return today.year + 5


def test_overview_headline_is_ours_to_use(client):
    _liquidity_funds(client)
    hero = plain(client.get("/").text).split('class="hero"')[1].split("</section>")[0]
    # Cash, stocks, the unlocked study fund and the deposit; not IRA, young study fund or pension.
    assert "Ours to use" in hero and '<span class="cur">₪</span>83,000' in hero
    assert "₪127,000" in plain(client.get("/networth").text)  # everything stays on Net worth


def test_liquidity_bar_adds_up_to_net_worth(client):
    from app import estimates, portfolio, projection
    unlocks = _liquidity_funds(client)
    totals = portfolio.liquidity(client.db, estimates.current_values(client.db))
    assert (totals["available"], totals["invested"], totals["locked"]) == (65_000_00, 18_000_00, 44_000_00)
    assert totals["available"] + totals["invested"] + totals["locked"] == projection.net_worth(client.db)["net"]
    assert totals["unlocks"] == {unlocks: 8_000_00}
    page = plain(client.get("/").text)
    bar = page.split('id="liquidity"')[1].split("</section>")[0]
    for text in ("Available now", "₪65,000", "Invested, can sell", "₪18,000", "Locked", "₪44,000",
                 f"₪8,000 unlocks in {unlocks}", 'class="liquidity"'):
        assert text in bar, text


def test_rows_show_who_owns_the_fund(client):
    for name, owner in (("Hers", "Dana Levi"), ("Ours", "joint")):
        acc = client.db.execute("INSERT INTO accounts (name, bucket, owner, institution) VALUES (?, 'long_term', ?, 'Bank')",
                                (name, owner)).lastrowid
        client.db.execute("INSERT INTO snapshots (account_id, date, balance, kind, created_at) VALUES (?, date('now'), 100000, 'entered', 'x')", (acc,))
    client.db.commit()
    for path in ("/accounts", "/accounts/goal/long_term", "/accounts/broker/Bank", "/funds", "/networth"):
        page = client.get(path).text
        assert 'title="Dana Levi">DL</span>' in page and 'title="Joint">Joint</span>' in page, path


def test_login_explains_passkeys_on_a_new_install(client):
    page = client.get("/login").text
    assert "A passkey signs you in" in page and "PhysioGit24/Alloc#run-it" in page
    client.db.execute("INSERT INTO credentials (user_id, credential_id, public_key, created_at) VALUES (1, x'01', x'02', 'x')")
    client.db.commit()
    assert "A passkey signs you in" not in client.get("/login").text


def test_overview_asks_for_a_missing_hishtalmut_date(client):
    acc = client.db.execute("INSERT INTO accounts (name, bucket) VALUES ('Undated fund', 'hishtalmut')").lastrowid
    client.db.execute("INSERT INTO snapshots (account_id, date, balance, kind, created_at) VALUES (?, date('now'), 100000, 'entered', 'x')", (acc,))
    client.db.commit()
    page = client.get("/").text
    assert 'aria-label="Ours to use"' in page
    bar = page.split('id="liquidity"')[1].split("</section>")[0]
    assert "Undated fund" in bar and f'href="/accounts/{acc}/edit">set the opening date</a>' in bar


def test_overview_points_to_net_worth_for_assets_and_debts(client):
    assert "Savings only." not in client.get("/").text
    client.post("/networth", data={"name": "Mortgage", "kind": "liability", "value": "100"})
    assert "Savings only." in client.get("/").text  # even with no savings to draw a bar of


def test_import_inside_setup_returns_to_setup(client, monkeypatch):
    client.db.execute("DELETE FROM settings WHERE key = 'setup_done'")
    client.db.commit()
    client.post("/setup/goals", data={"understood": "1"}, follow_redirects=False)
    _import_upload(client)
    r = client.post("/accounts/import/confirm", data={"take_1159094": "on"}, follow_redirects=False)
    assert r.headers["location"] == "/setup?step=funds"
    assert 'href="/setup">Continue setup' in client.get("/").text
    for step in ("funds", "review"):
        page = client.get(f"/setup?step={step}").text
        assert "Already added from your broker file" in page and "Fund A" in page
    client.post("/setup/accounts", data={"has_broker": "1"})
    assert "Investment account (already added from your broker file)" in plain(client.get("/setup?step=review").text)
    monkeypatch.setattr("app.lookup.lookup", lambda conn, q, bucket="": {"found": False})
    r = client.post("/setup/funds", data={"symbol": "1159094", "kind": "stocks", "units": "5"})
    assert "1159094 was already added from your broker file." in plain(r.text)
    # One typed before the file was imported is dropped rather than saved twice.
    typed = {"symbol": "1159094", "kind": "stocks", "place": "long_term", "units": 5.0, "source": "maya", "name": "Typed",
             "found": True, "currency": "ILS", "market": "", "exposure_currency": ""}
    draft = json.loads(client.db.execute("SELECT value FROM settings WHERE key = 'setup_draft'").fetchone()[0])
    client.db.execute("UPDATE settings SET value = ? WHERE key = 'setup_draft'", (json.dumps({**draft, "funds": [typed]}),))
    client.db.commit()
    client.post("/setup/finish", follow_redirects=False)
    assert 'href="/setup">Continue setup' not in client.get("/").text
    assert client.db.execute("SELECT COUNT(*) FROM accounts WHERE symbol = '1159094'").fetchone()[0] == 1


def test_split_step_continue_and_first_session_buy_step(client):
    month = f"{date.today():%Y-%m}"
    client.post("/accounts", data={"name": "Fund X", "bucket": "long_term", "target_pct": "50"})
    client.post(f"/session/{month}/plan", data={"savings_amount": "1000"})
    page = client.get(f"/session/{month}?step=split").text
    assert 'value="long_term"' in page and ">Continue</button>" in page
    r = client.post(f"/session/{month}/plan", data={"savings_amount": "1000", "choice": "long_term",
                    "alloc_short_term": "0", "next": "buy"}, follow_redirects=False)
    assert r.headers["location"] == f"/session/{month}?step=buy"
    buy = client.get(r.headers["location"]).text
    assert 'href="/accounts/goal/long_term">Edit targets' in buy
    assert "within its band" not in buy and "outside the" not in buy
    client.db.execute("INSERT INTO sessions (month, status, approved_at, created_at) VALUES ('2020-01', 'approved', '2020-01-02', '2020-01-02')")
    client.db.commit()
    buy = client.get(f"/session/{month}?step=buy").text
    assert "within its band" in buy or "outside the" in buy


def test_negative_free_cash_is_unticked_and_saves(client):
    from test_brokers import TX_HEAD, make_xlsx
    buy = ["A", "1159094", "ק/רצף", "12/10/2025", "12/10/2025", "3", "1", "1", "0", "0", "0", "300", "300", "0"]
    _import_upload(client, {"transactions": ("t.xlsx", make_xlsx([TX_HEAD, buy]))})
    page = plain(client.get("/accounts/import/preview").text)
    assert 'name="cash_take" >' in page and 'name="cash_amount" value="0"' in page
    assert "so the cash can't be worked out" in page.replace("&#39;", "'")
    r = client.post("/accounts/import/confirm", data={"take_1159094": "on", "cash_amount": "0"}, follow_redirects=False)
    assert r.headers["location"].startswith("/accounts?imported=1")


def test_setup_funds_searches_by_name_and_refuses_free_text(client, monkeypatch):
    client.db.execute("DELETE FROM settings WHERE key = 'setup_done'")
    client.db.commit()
    page = client.get("/setup?step=funds").text
    assert 'data-lookup="setup"' in page and 'aria-controls="fund-matches-stocks"' in page
    monkeypatch.setattr("app.lookup.lookup", lambda conn, q, bucket="": {"found": False})
    r = client.post("/setup/funds", data={"symbol": "S&P 500", "kind": "stocks", "units": "5"})
    assert "Pick a fund from the suggestions" in r.text and "add it once more" not in r.text


def test_year_card_needs_data_in_that_year(client, monkeypatch):
    monkeypatch.setattr("app.year.offered_year", lambda today: 2020)
    client.post("/accounts", data={"name": "A", "bucket": "long_term", "balance": "100"})
    assert "in review is ready" not in client.get("/").text
    client.db.execute("INSERT INTO sessions (month, status, created_at) VALUES ('2020-01', 'draft', 'x')")
    client.db.commit()
    assert "in review is ready" in client.get("/").text


def test_no_session_alert_for_a_month_before_the_household(conn):
    from app import alerts
    conn.execute("INSERT INTO users (name, created_at) VALUES ('Alex', '2026-10-02')")
    assert "session:2026-09" not in alerts.evaluate(conn, date(2026, 10, 9))
    assert "session:2026-10" in alerts.evaluate(conn, date(2026, 11, 9))


def test_dead_invite_says_so_on_load(client):
    from app import auth
    page = plain(client.get("/register?code=nope").text)
    assert "Ask the person who invited you for a new link." in page and 'id="register"' not in page
    code = auth.create_invite(client.db, "Alex")
    assert 'id="register"' in client.get(f"/register?code={code}").text


def test_partner_is_welcomed_once(client):
    client.db.execute("INSERT INTO audit_log (ts, user, action) VALUES ('x', 'Alex', 'setup_finished')")
    client.db.commit()
    assert "set up this app" not in client.get("/").text
    client.switch("Partner")
    # One span: the card is a flex box, which would put the name, the words and the link in columns.
    assert '<p class="year-card"><span><bdi>Alex</bdi> set up this app' in client.get("/").text
    assert "set up this app" not in client.get("/").text


def test_hebrew_names_are_isolated_and_setup_says_to_tick(client):
    client.post("/accounts", data={"name": "קרן כספית", "bucket": "long_term"})
    assert "\u2068קרן כספית\u2069" in client.get("/").text
    assert "<bdi>קרן כספית</bdi>" in client.get(f"/session/{date.today():%Y-%m}?step=balances").text
    client.db.execute("DELETE FROM accounts")
    client.db.execute("DELETE FROM settings WHERE key = 'setup_done'")
    client.db.commit()
    assert "Tick “I understand” to continue." in client.get("/setup?step=goals").text


def test_no_welcome_for_someone_already_using_the_app(client):
    client.db.execute("INSERT INTO audit_log (ts, user, action) VALUES ('x', 'Alex', 'setup_finished'), "
                      "('x', 'Partner', 'login'), ('x', 'Partner', 'plan_saved')")
    client.db.commit()
    client.switch("Partner")
    assert "set up this app" not in client.get("/").text


def test_hebrew_fund_in_a_transfer_is_isolated():
    from app import logic
    assert logic.isolate_transfer("Buy 5 units of קרן 1") == "Buy 5 units of \u2068קרן 1\u2069"
    assert logic.isolate_transfer("Invest in Long-term savings") == "Invest in Long-term savings"


def test_logo_files_are_served(client):
    for icon in client.get("/manifest.json").json()["icons"]:
        assert client.get(icon["src"]).status_code == 200
    assert client.get("/static/apple-touch-icon.png").status_code == 200
    assert 'src="/static/icon.svg"' in client.get("/login").text


def test_retirement_chart_follows_the_what_if_numbers(client):
    client.db.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('years_to_retirement', '20')")
    client.db.commit()
    chart = lambda q: client.get("/retirement" + q).text.split('id="whatif-chart"')[1].split("</figure>")[0]
    assert chart("?pension_monthly=1000") != chart("?pension_monthly=9000")


def test_activity_log_shows_the_last_fifty_and_the_week_range_is_gone(client):
    for n in range(60):
        client.db.execute("INSERT INTO audit_log (ts, user, action) VALUES ('2026-01-01T00:00:00', 'Alex', ?)", (f"act{n:02}",))
    client.db.commit()
    log = client.get("/audit").text
    assert "act59" in log and "act09" not in log
    assert "range=1w" not in client.get("/").text


def test_banner_shows_the_latest_price_date_on_every_page(client):
    client.db.execute("INSERT INTO market_data (kind, symbol, date, value, source, fetched_at) VALUES ('price', 'X', '2026-01-02', 1, 't', 'x')")
    client.db.commit()
    for path in ("/", "/goals"):
        page = client.get(path).text
        assert 'class="topbar app-bar"' in page and "Prices from 2026-01-02" in page, path


def test_banner_says_when_prices_are_old(client):
    client.db.execute("INSERT INTO market_data (kind, symbol, date, value, source, fetched_at) VALUES ('price', 'X', '2026-01-02', 1, 't', 'x')")
    client.db.commit()
    assert "Prices from 2026-01-02" in client.get("/").text
    client.db.execute("UPDATE market_data SET date = date('now')")
    client.db.commit()
    assert "Updated: " in client.get("/").text and "Prices from" not in client.get("/").text


def test_liquidity_percentages_add_to_100(client):
    from app.charts import percents
    assert percents([1, 1, 1]) == [34, 33, 33] and percents([0, 0]) == [0, 0]
    _liquidity_funds(client)
    bar = client.get("/").text.split('id="liquidity"')[1].split("</section>")[0]
    shown = [int(n) for n in re.findall(r'class="pc">(\d+)%', bar)]
    assert len(shown) == 3 and sum(shown) == 100


def _signed_out(client):
    client.app.dependency_overrides.clear()
    client.cookies.clear()
    return client


def test_language_switch_before_sign_in(client):
    tc = _signed_out(client)
    assert '<html lang="he" dir="rtl">' in tc.get("/login").text
    r = tc.post("/language", data={"language": "en", "next": "/register?code=x"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/register?code=x"
    cookie = r.headers["set-cookie"].lower()
    assert all(part in cookie for part in ("lang=en", "max-age=31536000", "samesite=lax", "httponly", "path=/"))
    assert "secure" not in cookie  # plain http in tests
    assert '<html lang="en" dir="ltr">' in tc.get("/login").text
    assert tc.post("/language", data={"language": "xx"}).status_code == 400
    for bad in ("//evil.com", "https://evil.com", "/\\evil.com", "/\t/evil.com", "", "/accounts", "/login/../accounts"):
        r = tc.post("/language", data={"language": "he", "next": bad}, follow_redirects=False)
        assert r.headers["location"] == "/login", bad
    r = tc.post("/language", data={"language": "en", "next": "/register?code=a%26b&x=//evil.com"}, follow_redirects=False)
    assert r.headers["location"] == "/register?code=a%26b"
    assert tc.post("/language", data={"language": "en"}, headers={"Origin": "https://evil.com"}).status_code == 403


def test_language_switch_shows_on_the_first_screens(client):
    client.db.execute("DELETE FROM settings WHERE key = 'setup_done'")
    client.db.commit()
    client.cookies.clear()
    for path in ("/login", "/register?code=x", "/setup"):
        page = client.get(path).text
        current = "en" if path == "/setup" else "he"  # setup is signed in: the person's saved language
        other = "he" if current == "en" else "en"
        assert f'value="{current}" lang="{current}" aria-pressed="true"' in page, path
        assert f'value="{other}" lang="{other}" aria-pressed="false"' in page, path


def test_language_switch_during_setup_saves_the_persons_language(client, monkeypatch):
    from app import auth
    monkeypatch.setattr(auth, "session_user", lambda request: client.users["Alex"])
    client.post("/language", data={"language": "he", "next": "/setup"}, follow_redirects=False)
    assert client.db.execute("SELECT language FROM users WHERE name = 'Alex'").fetchone()[0] == "he"
    assert client.db.execute("SELECT COUNT(*) FROM audit_log WHERE action = 'language_changed'").fetchone()[0] == 1


def test_the_language_saved_in_settings_stays_after_signing_out(client):
    client.post("/settings/language", data={"language": "he"}, follow_redirects=False)
    client.app.dependency_overrides.clear()
    assert '<html lang="he" dir="rtl">' in client.get("/login").text


def _another_day(monkeypatch):
    """A time zone whose date isn't the UTC one right now, as in Israel just after midnight."""
    monkeypatch.setenv("TZ", "Etc/GMT-14" if datetime.now(timezone.utc).hour >= 10 else "Etc/GMT+12")
    time.tzset()


def test_a_net_worth_value_is_dated_today_where_the_server_is(client, monkeypatch):
    _another_day(monkeypatch)
    try:
        client.post("/networth", data={"name": "Flat", "kind": "asset", "value": "100"})
        assert client.db.execute("SELECT date FROM net_values").fetchone()[0] == date.today().isoformat()
    finally:
        monkeypatch.undo()
        time.tzset()


def test_the_change_since_approval_counts_from_the_local_day(client, monkeypatch):
    monkeypatch.setenv("TZ", "Etc/GMT-14")  # 01:00 here is still yesterday in UTC, whatever the hour
    time.tzset()
    try:
        approved = datetime.combine(date.today(), dtime(1)).astimezone(timezone.utc).isoformat(timespec="seconds")
        client.post("/accounts", data={"name": "A", "bucket": "long_term"})
        client.db.execute("INSERT INTO snapshots (account_id, date, balance, kind, created_at) VALUES (?, ?, 10000, 'entered', 'x')",
                          (row_id(client.db, "accounts", 1), (date.today() - timedelta(days=40)).isoformat()))
        client.db.execute("INSERT INTO sessions (month, status, approved_at, created_at) VALUES ('2020-01', 'approved', ?, 'x')", (approved,))
        client.db.commit()
        client.post(f"/accounts/{row_id(client.db, 'accounts', 1)}/set", data={"field": "balance", "value": "150"})
        page = plain(client.get("/").text)
        assert "₪150" in page  # the balance was saved
        assert "+₪50" not in page  # both the balance and the approval are from today, so nothing changed since
    finally:
        monkeypatch.undo()
        time.tzset()


def test_saving_twice_is_stopped_on_the_server_version_only(client, tmp_path, monkeypatch):
    assert '<script src="/static/once.js"></script>' in client.get("/login").text
    monkeypatch.setenv("FD_LOCAL", "1")  # the phone's router.js does this itself, and lets a failed send be retried
    monkeypatch.setenv("FD_DB_PATH", str(tmp_path / "local.db"))
    from fastapi.testclient import TestClient
    from app import main
    assert "once.js" not in TestClient(main.create_app()).get("/").text


def test_the_image_keeps_israel_time():
    assert "\nENV TZ=Asia/Jerusalem\n" in (Path(__file__).parent.parent / "Dockerfile").read_text()


def test_back_to_the_split_step_keeps_a_split_typed_by_hand(client):
    month = f"{date.today():%Y-%m}"
    url, plan = f"/session/{month}?step=split", f"/session/{month}/plan"
    client.post("/goals", data={"name": "Trip", "bucket": "short_term", "target_amount": "24000",
                                "target_date": f"{date.today().year + 1}-12-31"})

    def ticked(url=url):
        page = client.get(url).text
        radios = re.findall(r'<input type="radio" name="choice" value="(\w+)"([^>]*)>', page)
        assert len(radios) == 2 and all("required" in attrs for _, attrs in radios)
        return [value for value, attrs in radios if "checked" in attrs], '<details class="card" open>' in page

    amount = {"savings_amount": "6000", "next": "split"}
    first = client.post(plan, data=amount, follow_redirects=False).headers["location"]
    assert first == url + "&fresh=1"  # nothing chosen yet
    assert ticked(first) == (["suggested"], False)
    assert f'href="{url}"' in client.get(f"/session/{month}?step=buy").text
    for data, expected in (({"choice": "suggested"}, "suggested"), ({"choice": "long_term", "alloc_short_term": "0"}, "long_term")):
        client.post(plan, data={"savings_amount": "6000", "next": "buy", **data})
        assert ticked() == ([expected], False)

    # The month is reopened, then goes through the amount step again with the same amount.
    assert f'href="{url}"' in client.get(f"/session/{month}").text
    opened = client.get(f"/session/{month}").url
    assert ticked(str(opened)) == (["long_term"], False)
    again = client.post(plan, data=amount, follow_redirects=False).headers["location"]
    assert again == url
    assert ticked(again) == (["long_term"], False)

    own = {"savings_amount": "6000", "next": "buy", "alloc_emergency": "1000", "alloc_short_term": "3500",
           "alloc_long_term": "", "notes": "my own split"}
    client.post(plan, data=own)
    assert ticked() == ([], True)
    # saving from the open box, with the numbers it shows, changes nothing
    page = client.get(url).text
    shown = dict(re.findall(r'name="(alloc_\w+)" inputmode="decimal"[^>]*?value="([^"]*)"', page))
    client.post(plan, data={**own, **shown, "notes": re.search(r'<textarea name="notes" rows="3">([^<]*)', page)[1]})
    assert dict(client.db.execute("SELECT bucket, amount FROM allocations")) == {
        "emergency": 1000_00, "short_term": 3500_00, "long_term": 1500_00}
    assert client.db.execute("SELECT notes FROM sessions WHERE month = ?", (month,)).fetchone()[0] == "my own split"
