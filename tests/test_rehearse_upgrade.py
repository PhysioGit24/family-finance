"""The rehearsal's before/after comparison, on a small database standing in for the previous release's."""
from app import db, gains
from scripts.rehearse_upgrade import compare, snapshot


def old_database(path):
    conn = db.connect(str(path))
    db.init(conn)
    # What the previous release lacked, and a mutual fund price it stored in agorot.
    conn.execute("DROP TABLE price_runs")
    conn.execute("DELETE FROM settings WHERE key LIKE 'maya_%'")
    conn.execute("PRAGMA user_version = 0")
    conn.execute("INSERT INTO accounts (id, name, bucket) VALUES (1, 'Demo QQQ', 'long_term')")
    conn.execute("INSERT INTO snapshots (id, account_id, date, balance, created_at) VALUES (1, 1, '2026-01-01', 500, 'x')")
    conn.execute("INSERT INTO market_data VALUES ('maya', '5123456', '2026-01-01', 'price', 150, 'ILS', 'x')")
    # A cost worked out from that price, plus one ticked purchase at the money really paid (20000).
    conn.execute("INSERT INTO accounts (id, name, bucket, symbol, price_source, shares, tracked_since, tracked_units, "
                 "tracked_basis) VALUES (2, 'Demo Fund', 'long_term', '5123456', 'maya', 1100, '2026-01-01', 1100, 15020000)")
    conn.execute("INSERT INTO sessions (id, month, created_at) VALUES (1, '2026-01', 'x')")
    conn.execute("INSERT INTO transfers (session_id, description, amount, applied) VALUES (1, 'x', 20000, ?)",
                 ('{"account_id": 2, "shares": 100}',))
    conn.commit()
    return conn


def test_the_upgrade_shows_only_expected_differences(tmp_path):
    path = tmp_path / "old.db"
    conn = old_database(path)
    before = snapshot(path)
    db.init(conn)
    gains.set_up(conn)
    after = snapshot(path)
    problems, expected = compare(before, after)
    assert problems == []
    assert {"user_version 0 -> 1", "new table: price_runs", "mutual fund prices divided by 100: 1",
            "settings added: maya_costs_rescaled, maya_funds_rescaled", "costs worked out from those prices corrected: 1"} <= set(expected)
    db.init(conn)
    assert snapshot(path) == after


def test_lost_and_changed_rows_are_problems(tmp_path):
    path = tmp_path / "old.db"
    conn = old_database(path)
    before = snapshot(path)
    conn.execute("DROP TRIGGER snapshots_no_delete")
    conn.execute("DELETE FROM snapshots")
    conn.execute("UPDATE accounts SET name = 'Other'")
    conn.execute("UPDATE market_data SET value = 15")  # not the one-off division by 100
    conn.execute("UPDATE accounts SET tracked_basis = 150200 WHERE id = 2")  # divided, the real purchase too
    conn.commit()
    problems, _ = compare(before, snapshot(path))
    assert "total changed: snapshots" in problems
    assert "row lost from snapshots: (1,)" in problems
    assert "changed: accounts (1,) name" in problems
    assert any(p.startswith("changed: market_data") for p in problems)
    assert "changed: accounts (2,) tracked_basis" in problems
