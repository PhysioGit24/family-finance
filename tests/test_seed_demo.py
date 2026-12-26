from datetime import date

import pytest

from app import estimates
from scripts import seed_demo


def test_demo_data_fills_every_page(client):
    client.db.execute("DELETE FROM users")
    client.db.commit()
    seed_demo.seed(client.db)
    for path in ("/", "/?view=goals", "/accounts", "/goals", "/calculator", "/exposure", "/networth",
                 "/returns", "/retirement", "/session", "/log", "/audit"):
        page = client.get(path)
        assert page.status_code == 200, path
    assert "Demo World Stocks" in client.get("/accounts/goal/long_term").text
    total = sum(v for v, _ in estimates.current_values(client.db).values())
    assert total == sum(row[-1] for row in seed_demo.TYPED) * 100 + sum(row[6] * row[7] for row in seed_demo.PRICED) * 100


def test_every_demo_name_is_marked_as_demo():
    assert all(row[0].startswith("Demo ") for row in seed_demo.TYPED + seed_demo.PRICED + seed_demo.GOALS)
    assert all(row[1].startswith("DEMO-") for row in seed_demo.PRICED)


def test_demo_data_refuses_a_database_in_use(conn):
    conn.execute("INSERT INTO goals (bucket, name, target_amount) VALUES ('short_term', 'Car', 1)")
    conn.commit()
    with pytest.raises(ValueError):
        seed_demo.seed(conn)
    assert conn.execute("SELECT COUNT(*) c FROM accounts").fetchone()["c"] == 0


@pytest.mark.parametrize("today", [date(2026, 1, 1), date(2026, 2, 1), date(2026, 3, 31), date(2028, 2, 29)])
def test_demo_data_seeds_on_any_day(conn, today):
    days = seed_demo.month_starts(today)
    assert len(days) == seed_demo.MONTHS and days == sorted(days) and days[-1] == today
    seed_demo.seed(conn, today)
    # the 11 months before this one are approved; this month's session is still to do
    months = today.year * 12 + today.month - 1
    assert [r[0] for r in conn.execute("SELECT month FROM sessions WHERE status = 'approved' ORDER BY month")] == [
        f"{m // 12}-{m % 12 + 1:02d}" for m in range(months - 11, months)]
