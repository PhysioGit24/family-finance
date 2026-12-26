import random

from app import calculator as c, logic
from app.db import set_setting

F = c.Fund


def funds():
    return [F(1, "S&P 500", 100_000_00, 50, 250_00), F(2, "Nasdaq", 27_000_00, 15, 180_00),
            F(3, "Europe", 56_000_00, 25, 90_00), F(4, "Bonds", 12_000_00, 10, 1000_00)]


def test_buy_only_spends_the_amount_in_whole_units_towards_targets():
    r = c.calculate(15_000_00, funds(), "long_term")
    assert len(r.plans) == 1 and r.plans[0].mode == "buy_only"
    p = r.plans[0]
    assert all(l.action == "buy" for l in p.lines)
    by = {l.account_id: l for l in p.lines}
    assert 3 not in by  # Europe is above target: no money goes there
    assert by[4].amount > by[2].amount  # Bonds is furthest below target
    for l in p.lines:
        assert l.amount == l.units * {1: 250_00, 2: 180_00, 4: 1000_00}[l.account_id]
    assert p.buys + p.cash_left == 15_000_00
    assert 0 <= p.cash_left < 180_00  # leftover is less than the cheapest unit


def test_long_term_never_sells_ira_offers_both():
    assert [p.mode for p in c.calculate(0, funds(), "long_term").plans] == ["buy_only"]
    assert "nothing needs selling" in c.calculate(15_000_00, funds(), "ira").note
    ira = c.calculate(0, funds(), "ira")  # rebalance only: buying can't fix Europe
    assert [p.mode for p in ira.plans] == ["buy_only", "buy_sell"]
    sells = [l for l in ira.plans[1].lines if l.action == "sell"]
    assert [l.fund_name for l in sells] == ["Europe"]  # 29% against a 25% ±2.5 band


def test_band_is_relative_to_target():
    fs = [F(1, "A", 32_00, 30), F(2, "B", 68_00, 70)]
    assert c.out_of_band(fs, {1: 32_00, 2: 68_00}, 10) == []  # 32% is inside 27-33
    assert [f.name for f in c.out_of_band(fs, {1: 34_00, 2: 66_00}, 10)] == ["A"]


def test_fees_and_minimum_trade_skip_tiny_buys():
    p = c.calculate(1_000_00, funds(), "long_term", fee=5_00, min_trade=500_00).plans[0]
    assert all(l.amount >= 500_00 for l in p.lines)
    assert p.fees == 5_00 * len(p.lines)
    assert p.buys + p.fees + p.cash_left == 1_000_00


def test_unknown_price_gives_amounts_and_a_note():
    fs = funds()
    fs[3].price = None
    r = c.calculate(15_000_00, fs, "long_term")
    bonds = next(l for l in r.lines if l.account_id == 4)
    assert bonds.units is None and bonds.amount > 0
    assert "Bonds" in r.note


def test_months_to_band_for_buy_only():
    fs = [F(1, "A", 80_000_00, 50, 1_00), F(2, "B", 20_000_00, 50, 1_00)]
    p = c.calculate(5_000_00, fs, "long_term").plans[0]
    assert p.out_of_band_after == ["A", "B"] and p.months_to_band and p.months_to_band > 1


def test_no_targets_explains_what_to_do():
    r = c.calculate(1_000_00, [F(1, "A", 100_00, 0)], "short_term")
    assert not r.plans and "target" in r.note


def test_calculator_page_plans(client):
    db = client.db
    db.execute("INSERT INTO accounts (name, bucket, portfolio) VALUES ('IRA S&P', 'long_term', 'ira'), "
               "('IRA Bonds', 'long_term', 'ira')")
    db.commit()
    ids = [r[0] for r in db.execute("SELECT id FROM accounts ORDER BY id")]
    for i, bal in zip(ids, (90_000_00, 10_000_00)):
        db.execute("INSERT INTO snapshots (account_id, date, balance, kind, created_at) VALUES (?, '2026-10-01', ?, 'entered', 'x')", (i, bal))
    db.commit()
    client.post("/accounts/goal/ira/funds", data={f"target_{ids[0]}": "70", f"target_{ids[1]}": "30"})
    page = client.get("/calculator?portfolio=ira&amount=10000")
    assert "Buy &amp; sell" in page.text and "Sell</span> <bdi>IRA S&amp;P" in page.text
    assert "Targets add up to 100%." in page.text


def test_now_vs_target_says_how_far_off_in_words(client):
    db = client.db
    for name, target, balance in (("On", 50, 50_000_00), ("Over", 20, 30_000_00), ("Under", 30, 20_000_00)):
        acc = db.execute("INSERT INTO accounts (name, bucket, target_pct) VALUES (?, 'long_term', ?)", (name, target)).lastrowid
        db.execute("INSERT INTO snapshots (account_id, date, balance, kind, created_at) VALUES (?, '2026-10-01', ?, 'entered', 'x')", (acc, balance))
    db.commit()
    page = client.get("/calculator").text
    for chip in ("On target", "+10.0 pts over", "−10.0 pts under"):
        assert f'<span class="status">{chip}</span>' in page


def test_an_amount_below_the_reserve_is_simply_kept():
    plan = c.calculate(100_00, funds(), reserve=350_00).plans[0]
    assert not plan.lines and plan.cash_left == 100_00


def test_session_approval_lists_unit_purchases(client):
    db = client.db
    db.execute("INSERT INTO accounts (name, bucket, target_pct, unit_price) VALUES ('World ETF', 'long_term', 100, 10000)")
    db.commit()
    set_setting(db, "calc_reserve", "35000")
    db.commit()
    month = logic.current_month()
    # 1000 ILS deposited, minus the 350 ILS set to stay in the account: 650 ILS invested,
    # 6 whole units at 100 ILS each.
    client.post(f"/session/{month}/plan", data={"savings_amount": "1000", "alloc_long_term": "1000"})
    client.approve(month)
    client.switch("Partner")
    client.approve(month)
    rows = [r[0] for r in db.execute("SELECT description FROM transfers")]
    assert rows == ["Buy 6 units of World ETF", "Left as cash from Long-term portfolio"]
    assert db.execute("SELECT SUM(amount) FROM transfers").fetchone()[0] == 1000_00  # nothing goes missing


def test_rounding_never_spends_more_than_there_is():
    rng = random.Random(1)
    for _ in range(3000):
        weights = [rng.randint(1, 50) for _ in range(rng.randint(2, 7))]
        funds = [F(i, f"F{i}", rng.choice((0, rng.randint(0, 10_000))), w * 100 / sum(weights))
                 for i, w in enumerate(weights)]
        cash = rng.randint(1, 10_000)
        result = c.calculate(cash, funds)
        plan = result.plans[0]
        assert plan.cash_left == cash - plan.buys and plan.cash_left >= 0, (cash, funds)
