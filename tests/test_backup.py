import csv
import io
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
import zipfile
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

import pytest

from fastapi.testclient import TestClient

from app import alerts, auth, backup, cli, db, estimates, i18n, jobs, main
from scripts import seed_demo

DAMAGED = "This file is damaged."
FOREIGN = "This isn't an Alloc backup."
NEWER = "This backup was made by a newer version of Alloc. Update Alloc first, then try again."


def _fill(conn):
    with db.transaction(conn):
        conn.execute("INSERT INTO users (name, created_at) VALUES ('Alex', 'x')")
        conn.execute("INSERT INTO accounts (id, name, bucket) VALUES (1, 'Secret fund', 'emergency')")
        conn.executemany("INSERT INTO snapshots (id, account_id, date, balance, created_at) "
                         "VALUES (new_id(), 1, '2026-01-01', ?, 'x')", [(n,) for n in range(2000)])


def test_a_copy_has_every_row_and_is_private(conn, tmp_path):
    _fill(conn)
    dest = tmp_path / "copy.db"
    counts = backup.copy(conn, dest)
    assert counts["snapshots"] == 2000 and counts["users"] == 1 and counts["accounts"] == 1
    for table, n in counts.items():
        assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == n
    assert dest.stat().st_mode & 0o777 == 0o600
    assert backup.check(dest) == counts
    assert [p.name for p in tmp_path.glob("*copy.db*")] == ["copy.db"]


def test_a_failed_copy_keeps_the_old_one(conn, tmp_path, monkeypatch):
    dest = tmp_path / "out" / "copy.db"
    dest.parent.mkdir()
    dest.write_bytes(b"old")

    def broken(path):
        raise backup.BackupError(DAMAGED)

    monkeypatch.setattr(backup, "check", broken)
    with pytest.raises(backup.BackupError):
        backup.copy(conn, dest)
    assert dest.read_bytes() == b"old" and list(dest.parent.iterdir()) == [dest]


def _sql(statement):
    def change(path):
        other = sqlite3.connect(path)
        other.execute(statement)
        other.commit()
        other.close()
    return change


def _overwrite(path):
    data = bytearray(path.read_bytes())
    quarter = len(data) // 4
    data[quarter:3 * quarter] = b"\xab" * (2 * quarter)
    path.write_bytes(data)


def _another_app(path):
    path.unlink()
    _sql("CREATE TABLE notes (t TEXT)")(path)


BAD = pytest.mark.parametrize("damage, message", [
    (lambda p: p.write_bytes(p.read_bytes()[:p.stat().st_size // 2]), DAMAGED),
    (_overwrite, DAMAGED),
    (lambda p: p.write_text("date,balance\n"), FOREIGN),
    (lambda p: p.write_bytes(b""), FOREIGN),
    (_another_app, FOREIGN),
    (_sql("PRAGMA user_version = 2"), NEWER),
    (_sql("ALTER TABLE accounts ADD COLUMN from_the_future TEXT"), NEWER),
    (_sql("CREATE INDEX from_the_future ON accounts(name)"), NEWER),
], ids=["truncated", "overwritten", "text", "empty", "another_app", "version", "column", "index"])


@BAD
def test_check_refuses(conn, tmp_path, damage, message):
    _fill(conn)
    path = tmp_path / "copy.db"
    backup.copy(conn, path)
    damage(path)
    before = path.read_bytes()
    with pytest.raises(backup.BackupError) as err:
        backup.check(path)
    assert str(err.value) == message and path.read_bytes() == before


def test_check_reads_a_raw_copy_of_a_live_database(conn, tmp_path):
    _fill(conn)
    raw = tmp_path / "raw.db"
    shutil.copy(tmp_path / "t.db", raw)
    shutil.copy(tmp_path / "t.db-wal", tmp_path / "raw.db-wal")
    before = raw.read_bytes()
    assert backup.check(raw)["snapshots"] == 2000 and raw.read_bytes() == before


def test_an_older_backup_is_accepted(conn, tmp_path):
    path = tmp_path / "copy.db"
    backup.copy(conn, path)
    _sql("PRAGMA user_version = 0")(path)
    _sql("DROP TABLE net_values")(path)
    assert backup.check(path)["users"] == 0
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION


def test_keep():
    end = date(2026, 12, 26)
    days = [end - timedelta(days=n) for n in range(400)]
    months = [(12, 26), (11, 30), (10, 31), (9, 30), (8, 31), (7, 31), (6, 30), (5, 31), (4, 30), (3, 31), (2, 28), (1, 31)]
    assert backup.keep(days) == ({end - timedelta(days=n) for n in range(7)}
                                 | {date(2026, 12, 13), date(2026, 12, 6)}
                                 | {date(2026, m, d) for m, d in months})
    quarterly = [date(y, m, 3) for y in range(2022, 2027) for m in (1, 4, 7, 10)]
    assert backup.keep(quarterly) == set(quarterly[-12:])
    assert backup.keep([end]) == {end} and backup.keep([]) == set()


# Task 2: the daily copy and its alerts

def _clock(monkeypatch, day):
    monkeypatch.setattr(backup, "now", lambda: f"{day}T10:00:00+00:00")


def _copies():
    return sorted(p.name for p in backup.folder().glob("*"))


def _backup_alerts(conn, today):
    return {k: m for k, (_, m) in alerts.evaluate(conn, today).items() if k.startswith("backup:")}


def _user(conn):
    with db.transaction(conn):
        conn.execute("INSERT INTO users (name, created_at) VALUES ('Alex', 'x')")


def test_no_copy_before_there_is_anyone(conn, tmp_path, monkeypatch):
    _clock(monkeypatch, "2026-03-01")
    backup.folder().mkdir()
    kept = backup.folder() / "alloc-2026-03-01.db"
    kept.write_bytes(b"yesterday's install")
    assert backup.run_daily(conn) is False
    assert kept.read_bytes() == b"yesterday's install" and backup.last_good(conn) == ""


def test_a_restored_app_is_copied_the_same_day(conn, tmp_path, monkeypatch):
    path = _backup_of_demo(conn, tmp_path)
    new = _new_app(tmp_path, monkeypatch)
    _clock(monkeypatch, "2026-03-01")
    backup.run_daily(new)  # the price service, before the restore
    backup.restore(new, path)
    backup.run_daily(new)
    assert backup.check(backup.folder() / "alloc-2026-03-01.db")["users"] == 2


def test_one_copy_a_day(conn, monkeypatch):
    _user(conn)
    _clock(monkeypatch, "2026-03-01")
    assert backup.run_daily(conn) is False  # good, and nothing had failed
    assert backup.last_good(conn) == "2026-03-01T10:00:00+00:00"
    made = (backup.folder() / "alloc-2026-03-01.db").stat().st_mtime_ns
    assert backup.run_daily(conn) is False
    assert _copies() == ["alloc-2026-03-01.db"]
    assert (backup.folder() / "alloc-2026-03-01.db").stat().st_mtime_ns == made


def test_retention_leaves_other_files_alone(conn, monkeypatch):
    _user(conn)
    backup.folder().mkdir()
    for name in ["finance.db", "alloc-notes.db"] + [f"alloc-2025-01-{d:02d}.db" for d in range(1, 21)]:
        (backup.folder() / name).write_bytes(b"x")
    _clock(monkeypatch, "2026-03-01")
    backup.run_daily(conn)
    left = _copies()
    assert "finance.db" in left and "alloc-notes.db" in left and "alloc-2026-03-01.db" in left
    assert "alloc-2025-01-01.db" not in left and len(left) < 15


def _no_fetching(monkeypatch):
    priced = []
    for name in ("update_fx", "update_cpi", "update_fund_list", "update_tracks", "update_purchase_rates"):
        monkeypatch.setattr(jobs, name, lambda *a, **k: None)
    monkeypatch.setattr(jobs.funds_list, "refresh_fees", lambda c: None)
    monkeypatch.setattr(jobs, "update_accounts", lambda *a: priced.append(1))
    return priced


def test_a_failed_copy_alerts_and_clears(conn, monkeypatch, capsys):
    priced = _no_fetching(monkeypatch)
    _fill(conn)
    _clock(monkeypatch, "2026-03-01")
    jobs.daily(conn)
    good = backup.folder() / "alloc-2026-03-01.db"
    _clock(monkeypatch, "2026-03-02")
    sound = backup.check

    def broken(path):
        raise backup.BackupError(f"{path} Secret fund")

    monkeypatch.setattr(backup, "check", broken)
    jobs.daily(conn, True)
    assert len(priced) == 2 and good.exists() and _copies() == [good.name]
    assert conn.execute("SELECT 1 FROM alerts WHERE key = 'backup:failed' AND resolved_at IS NULL").fetchone()
    assert backup.last_good(conn).startswith("2026-03-01")
    out = capsys.readouterr()
    assert "backup failed: BackupError" in out.err and "Secret" not in out.out + out.err
    monkeypatch.setattr(backup, "check", sound)
    assert backup.run_daily(conn) is True  # tried again the same day, and it changed to good
    assert "backup:failed" not in _backup_alerts(conn, date(2026, 3, 2))


def test_a_change_of_outcome_reaches_the_alerts_on_a_quiet_run(conn, monkeypatch):
    applied = []
    _no_fetching(monkeypatch)
    monkeypatch.setattr(jobs, "_apply", lambda c, full, push: applied.append(full))
    monkeypatch.setattr(jobs, "_ok_since", lambda c, day: set())
    with db.transaction(conn):
        db.set_setting(conn, "full_run_day", db.now()[:10])
    jobs.daily(conn)
    assert applied == []
    monkeypatch.setattr(backup, "run_daily", lambda c: True)
    jobs.daily(conn)
    assert applied == [False]


def test_old_or_missing_backup(conn, monkeypatch):
    today = date(2026, 3, 10)
    assert _backup_alerts(conn, today) == {}  # a new app
    with db.transaction(conn):
        conn.execute("INSERT INTO users (name, created_at) VALUES ('Alex', '2026-03-08T10:00:00+00:00')")
    assert _backup_alerts(conn, today) == {}
    assert _backup_alerts(conn, today + timedelta(days=1)) == {"backup:old": "There is no backup yet."}
    with db.transaction(conn):
        db.set_setting(conn, "backup_last_ok", "2026-03-08T10:00:00+00:00")
    assert _backup_alerts(conn, today) == {}
    assert _backup_alerts(conn, today + timedelta(days=1)) == {"backup:old": "The last good backup is from 8 Mar 2026."}
    assert alerts._href("backup:old") == "/settings#backups"


def _full_disk(monkeypatch):
    monkeypatch.setattr(backup.shutil, "disk_usage", lambda p: shutil._ntuple_diskusage(10**12, 10**12, 10**8))


def test_nearly_full_disk(conn, monkeypatch):
    assert not backup.disk_low()
    _full_disk(monkeypatch)
    assert "backup:disk" in _backup_alerts(conn, date(2026, 3, 10))


def test_unwritable_folder(conn, tmp_path, monkeypatch):
    _user(conn)
    (tmp_path / "file").write_text("")
    monkeypatch.setenv("FD_BACKUP_DIR", str(tmp_path / "file" / "backup"))
    assert backup.run_daily(conn) is True
    assert "backup:failed" in _backup_alerts(conn, date(2026, 3, 10))


def test_nothing_on_the_phone(conn, monkeypatch):
    _no_fetching(monkeypatch)
    monkeypatch.setenv("FD_LOCAL", "1")
    with db.transaction(conn):
        conn.execute("INSERT INTO users (name, created_at) VALUES ('Alex', '2020-01-01')")
        db.set_setting(conn, "backup_last_error", "1")
    _full_disk(monkeypatch)
    jobs.daily(conn)
    assert not backup.folder().exists() and _backup_alerts(conn, date(2026, 3, 10)) == {}


def test_backup_alerts_in_hebrew_and_the_push_says_nothing(conn, monkeypatch):
    with db.transaction(conn):
        conn.execute("INSERT INTO users (name, created_at) VALUES ('Alex', '2020-01-01')")
        db.set_setting(conn, "backup_last_error", "1")
    _full_disk(monkeypatch)
    messages = list(_backup_alerts(conn, date(2026, 3, 10)).values())
    with db.transaction(conn):
        db.set_setting(conn, "backup_last_ok", "2026-03-01T10:00:00+00:00")
    messages.append(_backup_alerts(conn, date(2026, 3, 10))["backup:old"])
    assert len(messages) == 4
    for message in messages:
        assert not re.search("[A-Za-z]", i18n.tr(message, "he")), message
    sent = []
    monkeypatch.setenv("FD_NTFY_URL", "http://ntfy.invalid/x")
    monkeypatch.setattr(alerts, "_push", sent.append)
    alerts.refresh(conn, date(2026, 3, 10))
    assert alerts.notify(conn) and re.fullmatch(r"Alloc: \d+ new alerts\. Open the app to see them\.", sent[0])


# Task 3: restore into an empty app

NOT_EMPTY = "This app already has data. A backup can only be loaded into an empty one."
PUBLIC = ("market_data", "fx", "source_status", "price_runs", "fund_list", "fund_fees", "fund_tracks")


def _rows(conn) -> dict[str, Counter]:
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")]
    out = {}
    for t in tables:
        columns = ", ".join(sorted(r[1] for r in conn.execute(f"PRAGMA table_info({t})")))
        out[t] = Counter(tuple(r) for r in conn.execute(f"SELECT {columns} FROM {t}"))
    return out


def _new_app(tmp_path, monkeypatch):
    monkeypatch.setenv("FD_DB_PATH", str(tmp_path / "new" / "finance.db"))
    new = db.connect()
    db.init(new)
    return new


def _backup_of_demo(conn, tmp_path):
    seed_demo.seed(conn)
    path = tmp_path / "copy.db"
    backup.copy(conn, path)
    return path


def test_the_drill(conn, tmp_path, monkeypatch, capsys):
    seed_demo.seed(conn)
    user = conn.execute("SELECT id, name, language FROM users ORDER BY id").fetchone()
    with db.transaction(conn):
        conn.execute("INSERT INTO credentials (user_id, credential_id, public_key, created_at) VALUES (?, x'01', x'02', 'x')", (user["id"],))
        conn.execute("INSERT INTO login_sessions (token_hash, user_id, created_at, expires_at) VALUES ('h', ?, 'x', 'x')", (user["id"],))
        conn.execute("INSERT INTO invites VALUES ('h', 'Demo One', 'x', 0)")
        conn.execute("INSERT INTO auth_challenges VALUES ('h', 'login', 'c', NULL, 'x')")
        conn.execute("INSERT INTO fx VALUES ('2026-01-01', 'USD', 3.5)")
        conn.execute("INSERT INTO alerts (key, kind, message, created_at) VALUES ('k', 'stale', 'm', 'x')")
        db.set_setting(conn, "backup_last_ok", "2026-01-01")
    total = sum(v for v, _ in estimates.current_values(conn).values())
    path = tmp_path / "copy.db"
    backup.copy(conn, path)
    db.init(conn)  # as at any start: fills the blank tax methods the seed leaves
    source = _rows(conn)

    monkeypatch.setenv("FD_DB_PATH", str(tmp_path / "new" / "finance.db"))
    app = main.create_app()
    new = db.connect()
    before = _rows(new)
    cli.main(["restore", str(path)])
    out = capsys.readouterr().out
    assert re.search(r"accounts +8\b", out) and "invite" in out and "Demo" not in out
    assert ("Passkeys removed since this backup work again. Check Settings, Your passkeys, and remove any you don't "
            "recognise or no longer have.") in out.splitlines()
    restored = _rows(new)

    assert set(restored) == set(source)
    for table in source:
        if table in ("login_sessions", "invites", "auth_challenges"):
            assert not restored[table], table
        elif table == "settings":
            assert restored[table] == Counter({r: n for r, n in source[table].items() if not r[0].startswith("backup_")})
        elif table == "audit_log":
            added = restored[table] - source[table] - before[table]
            assert not source[table] - restored[table] and len(added) == 1
            action = new.execute("SELECT action FROM audit_log ORDER BY id DESC LIMIT 1").fetchone()[0]
            assert action == "backup_restored"
        elif table in PUBLIC + ("alerts",):
            assert not source[table] - restored[table], table
        else:
            assert restored[table] == source[table], table
    assert restored["users"] and restored["sessions"] and restored["allocations"] and restored["snapshots"]

    app.dependency_overrides[app.state.current_user] = lambda: dict(user)
    client = TestClient(app, headers={"Origin": "http://testserver"})
    for page in ("/", "/accounts", "/goals", "/networth", "/retirement", "/session", "/log", "/settings"):
        assert client.get(page).status_code == 200, page
    assert sum(v for v, _ in estimates.current_values(new).values()) == total

    assert new.execute("SELECT 1 FROM sessions WHERE status = 'approved'").fetchone()
    for statement in ("UPDATE sessions SET notes = 'x' WHERE status = 'approved'",
                      "UPDATE snapshots SET balance = 0", "DELETE FROM audit_log"):
        with pytest.raises(sqlite3.IntegrityError):
            new.execute(statement)


@pytest.mark.parametrize("statement", [
    "INSERT INTO users (name, created_at) VALUES ('New', 'x')",
    "INSERT INTO accounts (name, bucket) VALUES ('New', 'emergency')",
    "INSERT INTO net_items (name, kind) VALUES ('Home', 'asset')",
    "INSERT INTO settings (key, value) VALUES ('setup_draft', '{}')",
])
def test_restore_needs_an_empty_app(conn, tmp_path, monkeypatch, statement):
    path = _backup_of_demo(conn, tmp_path)
    new = _new_app(tmp_path, monkeypatch)
    with db.transaction(new):
        new.execute(statement)
    db.init(new)  # the command runs it first
    before = _rows(new)
    with pytest.raises(SystemExit) as err:
        cli.main(["restore", str(path)])
    assert err.value.code == NOT_EMPTY and _rows(new) == before


def test_signing_in_or_inviting_first_does_not_block_a_restore(conn, tmp_path, monkeypatch):
    with db.transaction(conn):
        conn.execute("INSERT INTO invites VALUES ('old-link', 'Demo One', 'x', 0)")
    path = _backup_of_demo(conn, tmp_path)
    new = _new_app(tmp_path, monkeypatch)
    auth.create_invite(new, "Demo One")
    with db.transaction(new):
        new.execute("INSERT INTO auth_challenges VALUES ('h', 'login', 'c', NULL, 'x')")
    invite = [tuple(r) for r in new.execute("SELECT * FROM invites")]
    assert backup.restore(new, path)["users"] == 2
    assert [tuple(r) for r in new.execute("SELECT * FROM invites")] == invite
    assert new.execute("SELECT COUNT(*) FROM auth_challenges").fetchone()[0] == 1


@BAD
def test_restore_refuses_a_bad_file(conn, tmp_path, monkeypatch, damage, message):
    _fill(conn)
    path = tmp_path / "copy.db"
    backup.copy(conn, path)
    damage(path)
    new = _new_app(tmp_path, monkeypatch)
    before = _rows(new)
    with pytest.raises(backup.BackupError) as err:
        backup.restore(new, path)
    assert str(err.value) == message and _rows(new) == before


def test_a_restore_that_fails_half_way_changes_nothing(conn, tmp_path, monkeypatch):
    path = _backup_of_demo(conn, tmp_path)
    new = _new_app(tmp_path, monkeypatch)
    before = _rows(new)
    new.execute("CREATE TEMP TRIGGER boom BEFORE INSERT ON sessions BEGIN SELECT RAISE(ABORT, 'x'); END")  # the last table
    with pytest.raises(backup.BackupError):
        backup.restore(new, path)
    assert _rows(new) == before and not new.in_transaction


def test_an_older_backup_restores_and_is_not_written(conn, tmp_path, monkeypatch):
    path = _backup_of_demo(conn, tmp_path)
    _sql("ALTER TABLE users DROP COLUMN language")(path)
    _sql("PRAGMA user_version = 0")(path)
    before = path.read_bytes()
    new = _new_app(tmp_path, monkeypatch)
    assert backup.restore(new, path)["users"] == 2
    assert {r[0] for r in new.execute("SELECT language FROM users")} == {"en"} and path.read_bytes() == before


def test_what_the_new_app_already_has(conn, tmp_path, monkeypatch):
    with db.transaction(conn):
        conn.execute("INSERT INTO fx VALUES ('2026-01-01', 'USD', 3.5)")
        conn.execute("INSERT INTO alerts (id, key, kind, message, created_at) VALUES (7, 'k', 'stale', 'old app', 'x')")
        conn.execute("INSERT INTO goals (id, bucket, name, target_amount) VALUES (?, 'short_term', 'Car', 1)", (2**52,))
        db.set_setting(conn, "monthly_expenses", "123")
    path = tmp_path / "copy.db"
    backup.copy(conn, path)
    new = _new_app(tmp_path, monkeypatch)
    with db.transaction(new):
        new.execute("INSERT INTO fx VALUES ('2026-01-01', 'USD', 4.0)")
        new.execute("INSERT INTO alerts (id, key, kind, message, created_at) VALUES (8, 'k', 'stale', 'new app', 'x')")
    monkeypatch.setattr(db, "_last_id", 0)
    backup.restore(new, path)
    assert new.execute("SELECT rate FROM fx").fetchone()[0] == 4.0
    assert [tuple(r) for r in new.execute("SELECT id, message FROM alerts")] == [(7, "old app")]
    assert db.get_setting(new, "monthly_expenses") == "123"
    assert db.new_id() > 2**52


def test_a_path_that_cannot_be_used_is_one_line(conn, tmp_path):
    for command in (["restore", str(tmp_path / "missing.db")], ["restore", str(tmp_path)],
                    ["backup", str(tmp_path / "missing" / "copy.db")], ["backup", str(tmp_path)]):
        with pytest.raises(SystemExit) as err:
            cli.main(command)
        assert isinstance(err.value.code, str) and "\n" not in err.value.code, command


# Task 4: exports from Settings

NOT_MONEY = {  # integer columns that are IDs, flags and counts
    "id", "user_id", "account_id", "holding_id", "session_id", "item_id", "active", "done", "estimated", "notified",
    "fetched", "total",
}


def _demo(client):
    client.db.execute("DELETE FROM users")
    client.db.commit()
    seed_demo.seed(client.db)
    user = client.db.execute("SELECT id, name, language FROM users ORDER BY id").fetchone()
    client.users["Alex"].update(dict(user))


@pytest.fixture
def fresh(monkeypatch):
    """Signed in with a passkey just now, as in tests/test_riseup_web.py."""
    monkeypatch.setattr(auth, "fresh_sign_in", lambda request: True)
    monkeypatch.setattr(auth, "current_passkey", lambda request: 1)


def _zip(client) -> dict[str, str]:
    r = client.post("/settings/export/csv")
    assert r.status_code == 200 and re.search(r'filename="alloc-\d{4}-\d\d-\d\d\.zip"', r.headers["content-disposition"])
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        assert all(z.read(n).startswith(b"\xef\xbb\xbf") for n in z.namelist() if n.endswith(".csv"))
        return {n: z.read(n).decode("utf-8-sig") for n in z.namelist()}


def _table(files, name) -> list[dict]:
    return list(csv.DictReader(io.StringIO(files[f"{name}.csv"])))


def test_every_table_and_integer_column_is_accounted_for(conn):
    for table in _rows(conn):
        if table in backup.LEFT_OUT:
            continue
        for r in conn.execute(f"PRAGMA table_info({table})").fetchall():
            if r["type"] == "INTEGER":
                assert r["name"] in backup.MONEY.get(table, set()) or r["name"] in NOT_MONEY, f"{table}.{r['name']}"
    for table, columns in backup.MONEY.items():
        assert columns <= {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}, table


def test_the_csv_download(client, fresh):
    _demo(client)
    c = client.db
    account = c.execute("SELECT id FROM accounts ORDER BY id").fetchone()[0]
    with db.transaction(c):
        c.execute("UPDATE accounts SET name = 'קרן, שלנו', institution = '=1+1', track = '-x' WHERE id = ?", (account,))
        for n, balance in ((1, -5), (2, 123456)):
            c.execute("INSERT INTO snapshots (id, account_id, date, balance, created_at) VALUES (?, ?, '2026-01-01', ?, 'x')",
                      (n, account, balance))
        c.execute("INSERT INTO credentials (user_id, credential_id, public_key, created_at) "
                  "VALUES (?, 'cred-secret', 'key-secret', 'x')", (client.users["Alex"]["id"],))
        c.execute("INSERT INTO invites VALUES ('invite-hash', 'x', 'x', 0)")
        c.execute("INSERT INTO login_sessions (token_hash, user_id, created_at, expires_at) VALUES ('token-hash', ?, 'x', 'x')",
                  (client.users["Alex"]["id"],))
        c.execute("INSERT INTO auth_challenges VALUES ('handle-hash', 'login', 'challenge-secret', NULL, 'x')")
        c.execute("INSERT INTO riseup_connection VALUES (1, 'riseup-secret', 'x', 'x')")
        for key, value in {"setup_draft": "draft-secret", "broker_import:1": "import-secret", "riseup_cushion": "",
                           "calc_fee": "5", "income_2026": "25000000", "other_income_2026_1": "7"}.items():
            db.set_setting(c, key, value)
    files = _zip(client)
    tables = set(_rows(c))
    assert set(files) == {"README.txt"} | {f"{t}.csv" for t in tables - backup.LEFT_OUT}
    everything = "".join(files.values())
    for secret in ("cred-secret", "key-secret", "invite-hash", "token-hash", "handle-hash", "challenge-secret",
                   "riseup-secret", "draft-secret", "import-secret"):
        assert secret not in everything, secret
    for table in tables:
        assert table in files["README.txt"]
        for r in c.execute(f"PRAGMA table_info({table})"):
            assert table in backup.LEFT_OUT or r["name"] in files["README.txt"]
    balances = {r["id"]: r["balance"] for r in _table(files, "snapshots")}
    assert balances["1"] == "-0.05" and balances["2"] == "1234.56"
    row = next(r for r in _table(files, "accounts") if r["id"] == str(account))
    assert row["name"] == "קרן, שלנו" and row["institution"] == "'=1+1" and row["track"] == "'-x" and row["shares"] == ""
    settings = {r["key"]: r["value"] for r in _table(files, "settings")}
    assert "setup_draft" not in settings and "broker_import:1" not in settings
    assert settings["monthly_expenses"] == "15000.00" and settings["calc_fee"] == "0.05"
    assert settings["income_2026"] == "250000.00" and settings["other_income_2026_1"] == "0.07"
    assert settings["riseup_cushion"] == "" and settings["years_to_retirement"] == "20"


def test_the_database_download_and_the_audit(client, fresh, tmp_path, monkeypatch):
    temp = tmp_path / "temp"
    temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    _demo(client)
    before = client.db.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]
    r = client.post("/settings/export/db")
    assert r.status_code == 200 and re.search(r'filename="alloc-\d{4}-\d\d-\d\d\.db"', r.headers["content-disposition"])
    assert r.headers["cache-control"] == "no-store"
    path = tmp_path / "got.db"
    path.write_bytes(r.content)
    assert backup.check(path)["accounts"] == 8
    _zip(client)
    added = [tuple(r) for r in client.db.execute("SELECT action, detail FROM audit_log ORDER BY id LIMIT -1 OFFSET ?", (before,))]
    assert added == [("data_exported", '{"format": "database"}'), ("data_exported", '{"format": "csv"}')]
    assert list(temp.iterdir()) == []


@pytest.mark.parametrize("path", ["/settings/export/csv", "/settings/export/db"])
@pytest.mark.parametrize("error", [OSError("disk full"), sqlite3.OperationalError("locked"),
                                   backup.BackupError("This file is damaged.")], ids=["disk", "database", "check"])
def test_a_failed_export_leaves_nothing(client, fresh, tmp_path, monkeypatch, path, error):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    before = set(tmp_path.iterdir())

    def broken(*args):
        raise error

    monkeypatch.setattr(backup, "export_zip" if path.endswith("csv") else "copy", broken)
    r = client.post(path)
    assert r.status_code == 503 and "content-disposition" not in r.headers
    assert "The file couldn&#39;t be made. Nothing was changed. Try again." in r.text and str(error) not in r.text
    client.cookies.set("lang", "he", domain="testserver.local")  # the error page reads the session, not the override
    assert "לא הצלחנו להכין את הקובץ" in client.post(path).text
    assert set(tmp_path.iterdir()) == before
    assert not client.db.execute("SELECT 1 FROM audit_log WHERE action = 'data_exported'").fetchone()


@pytest.mark.parametrize("path", ["/settings/export/csv", "/settings/export/db"])
def test_who_can_export(client, tmp_path, monkeypatch, path):
    assert client.post(path, headers={"Origin": "http://evil.example"}).status_code == 403
    client.app.dependency_overrides.clear()  # signed out
    r = client.post(path, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login" and "content-disposition" not in r.headers
    monkeypatch.setenv("FD_LOCAL", "1")
    monkeypatch.setenv("FD_DB_PATH", str(tmp_path / "phone.db"))
    phone = TestClient(main.create_app(), headers={"Origin": "http://testserver"})
    assert phone.post(path).status_code == 404
    assert 'id="backups"' not in phone.get("/settings").text


def test_the_settings_card(client, fresh):
    page = client.get("/settings").text
    assert 'id="backups"' in page and "No backup yet" in page and 'action="/passkeys/reauth"' not in page
    assert page.count('<button class="secondary">Download') == 2  # a plain button gets no style and a small tap target
    with db.transaction(client.db):
        db.set_setting(client.db, "backup_last_ok", "2026-03-08T10:00:00+00:00")
    assert "Last good backup: 8 Mar 2026" in client.get("/settings").text
    client.users["Alex"]["language"] = "he"
    page = client.get("/settings").text
    assert "הגיבוי התקין האחרון: 8 במרץ 2026" in page and "Download" not in page


def test_temporary_files_of_a_killed_run_are_removed_after_a_day(conn, monkeypatch):
    _user(conn)
    backup.folder().mkdir()
    old = [backup.folder() / f".alloc-dead.tmp{s}" for s in ("", "-wal", "-shm", "-journal")]
    young, other = backup.folder() / ".alloc-running.tmp", backup.folder() / ".other.tmp"
    for path in old + [young, other]:
        path.write_bytes(b"x")
    for path in old + [other]:
        os.utime(path, (time.time() - 90000,) * 2)
    seen = []
    sound = backup.check
    monkeypatch.setattr(backup, "check", lambda path: seen.append(os.path.basename(path)) or sound(path))
    backup.run_daily(conn)
    assert not any(p.exists() for p in old) and young.exists() and other.exists()
    assert seen[0].startswith(".alloc-") and seen[0].endswith(".tmp")


def test_backup_refuses_to_write_over_the_live_database(conn, tmp_path):
    _fill(conn)
    link = tmp_path / "link.db"
    link.symlink_to(tmp_path / "t.db")
    for dest in (tmp_path / "t.db", link):
        with pytest.raises(SystemExit) as err:
            cli.main(["backup", str(dest)])
        assert err.value.code == "That is the live database. Choose another file."
    assert link.is_symlink() and conn.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0] == 2000


@pytest.mark.parametrize("missing", ["fresh_sign_in", "current_passkey"], ids=["old_sign_in", "no_passkey"])
def test_the_downloads_ask_for_a_fresh_passkey_sign_in(client, fresh, monkeypatch, missing):
    monkeypatch.setattr(auth, missing, lambda request: None)
    built = []
    monkeypatch.setattr(backup, "export_zip", lambda *a: built.append(a))
    monkeypatch.setattr(backup, "copy", lambda *a: built.append(a))
    for path in ("/settings/export/csv", "/settings/export/db"):
        r = client.post(path, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/settings#backups" and "content-disposition" not in r.headers
    assert not built and not client.db.execute("SELECT 1 FROM audit_log WHERE action = 'data_exported'").fetchone()
    for language, words in (("en", ("For safety, sign in again first.", "Sign out and sign in again",
                                    "After signing in, come back to Settings to download your data.", "No backup yet",
                                    "These files are not encrypted.", "Automatic copies are kept on this computer.")),
                            ("he", ("מטעמי בטיחות, היכנסו קודם מחדש.", "יציאה וכניסה מחדש",
                                    "אחרי הכניסה, חזרו להגדרות כדי להוריד את הנתונים.", "עדיין אין גיבוי"))):
        client.users["Alex"]["language"] = language
        page = client.get("/settings").text
        assert 'action="/passkeys/reauth"' in page and 'action="/settings/export/' not in page
        for word in words:
            assert word in page, word


# ---- the server scripts in deploy/, with fake commands on PATH ---------------

DEPLOY = Path(__file__).resolve().parent.parent / "deploy"


def _fakes(tmp_path, **commands):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    for name, body in commands.items():
        (bin_dir / name).write_text("#!/bin/sh\n" + body + "\n")
        (bin_dir / name).chmod(0o755)
    return {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}


@pytest.mark.parametrize("broken, locked, ntfy, code, alerts", [
    ("offsite", False, True, 1, 1), ("usb", False, True, 1, 1), ("", False, True, 0, 0),
    ("", True, True, 1, 1), ("offsite", False, False, 1, 0),
])
def test_offsite_backup_tries_every_repository_and_says_when_it_failed(tmp_path, broken, locked, ntfy, code, alerts):
    log = tmp_path / "log"
    env = _fakes(tmp_path, docker="exit 0", mountpoint=f"exit {int(locked)}",
                 restic=f'echo "restic $RESTIC_REPOSITORY $1" >> {log}; [ "$RESTIC_REPOSITORY" != "{broken}" ]',
                 # the alert itself fails too: it must not change the exit code
                 curl=f'echo "curl $* $(cat)" >> {log}; exit 7')
    config = tmp_path / "backup.env"
    config.write_text("RESTIC_REPOSITORY=offsite\nLOCAL_REPOSITORY=usb\n"
                      + ("FD_NTFY_URL=https://ntfy.invalid/topic\n" if ntfy else ""))
    env.pop("FD_NTFY_URL", None)
    result = subprocess.run(["bash", str(DEPLOY / "backup.sh")], env={**env, "BACKUP_ENV": str(config)},
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == code, result.stderr
    lines = log.read_text().splitlines() if log.exists() else []
    if not locked:
        assert {"restic offsite backup", "restic usb backup"} <= set(lines)
    sent = [line for line in lines if line.startswith("curl")]
    assert len(sent) == alerts
    if sent:
        assert "The off-site backup failed. Check the server." in sent[0]
        assert "ntfy.invalid/topic" not in sent[0].split(' url = ')[0]  # the private address isn't in the process list


@pytest.mark.parametrize("fails", ["luksFormat", "open", ""])
def test_volume_setup_can_be_run_again_after_a_mistyped_passphrase(tmp_path, fails):
    env = _fakes(tmp_path, cryptsetup=f'[ "$1" != "{fails}" ]', fallocate='touch "$3"', **{
        "mkfs.ext4": "exit 0", "mount": "exit 0", "install": "exit 0", "touch": '/usr/bin/touch "$@" 2>/dev/null; exit 0',
        "chown": "exit 0"})
    script = tmp_path / "setup.sh"  # the same script without the root check, which a test can't pass
    script.write_text("".join(line for line in (DEPLOY / "setup-encrypted-volume.sh").read_text().splitlines(True)
                              if "$EUID" not in line))
    image = tmp_path / "volume.img"
    env.update(IMG=str(image), MNT=str(tmp_path / "mnt"))
    run = lambda: subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True, timeout=60)
    assert (run().returncode == 0) == (not fails)
    assert image.exists() == (not fails)
    image.write_text("an existing volume")
    assert run().returncode == 1 and image.read_text() == "an existing volume"
