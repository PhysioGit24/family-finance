"""The app watching the price updater."""
import asyncio
import io
from datetime import datetime, timedelta, timezone
from email.header import decode_header, make_header

import pytest

from app import alerts, db, jobs, watch

START = datetime(2026, 10, 20, 12, tzinfo=timezone.utc)
HOUR = timedelta(hours=1)


@pytest.fixture
def pushes(monkeypatch):
    monkeypatch.setenv("FD_NTFY_URL", "https://ntfy.example/topic")
    sent = []
    monkeypatch.setattr(alerts, "_push", sent.append)
    return sent


def check(conn, when):
    async def go():
        await watch.check(conn, asyncio.Lock(), START, when)
    asyncio.run(go())


def ran(conn, when):
    with db.transaction(conn):
        db.set_setting(conn, "last_run_at", when.isoformat())


def test_silent_while_healthy_and_for_26_hours_after_the_start(conn, pushes):
    check(conn, START + 26 * HOUR)
    ran(conn, START + 30 * HOUR)
    check(conn, START + 56 * HOUR)
    assert pushes == []


def test_late_pushes_once_and_rearms(conn, pushes):
    check(conn, START + 27 * HOUR)
    check(conn, START + 28 * HOUR)  # the state is in the database, so a restart doesn't repeat it
    assert len(pushes) == 1 and "over a day" in pushes[0]
    ran(conn, START + 29 * HOUR)
    check(conn, START + 30 * HOUR)
    check(conn, START + 56 * HOUR)
    assert len(pushes) == 2


def test_failed_push_is_tried_again(conn, pushes, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(alerts, "_push", lambda text: 1 / 0)
        check(conn, START + 27 * HOUR)
    check(conn, START + 28 * HOUR)
    check(conn, START + 29 * HOUR)
    assert len(pushes) == 1


@pytest.mark.parametrize("days, fetched, warned", [(6, 0, False), (7, 97, True), (7, 98, False)])
def test_low_rate_needs_a_week_and_is_its_own_problem(conn, pushes, days, fetched, warned):
    conn.executemany("INSERT INTO price_runs VALUES (?, ?, 100)",
                     [((START - timedelta(days=i)).date().isoformat(), fetched) for i in range(days)])
    ran(conn, START)
    check(conn, START + HOUR)
    check(conn, START + 2 * HOUR)
    assert len(pushes) == warned
    check(conn, START + 27 * HOUR)  # late as well: a second, separate push
    assert any("over a day" in p for p in pushes)


def test_nothing_without_ntfy(conn, pushes, monkeypatch):
    monkeypatch.delenv("FD_NTFY_URL")
    check(conn, START + 99 * HOUR)
    assert pushes == [] and db.get_setting(conn, "watch_late_sent") == ""


def test_push_holds_no_lock_or_transaction_and_leaves_the_loop_free(conn, monkeypatch):
    monkeypatch.setenv("FD_NTFY_URL", "https://ntfy.example/topic")
    seen = []

    async def go():
        lock, loop = asyncio.Lock(), asyncio.get_running_loop()

        async def probe():
            seen.append((lock.locked(), conn.in_transaction))

        # only returns if the event loop is still running while the push is
        monkeypatch.setattr(alerts, "_push", lambda text: asyncio.run_coroutine_threadsafe(probe(), loop).result(5))
        await watch.check(conn, lock, START, START + 27 * HOUR)

    asyncio.run(go())
    assert seen == [(False, False)]


def test_loop_checks_hourly_and_survives_an_error(monkeypatch):
    ticks, checks = [], []

    async def sleep(seconds):
        ticks.append(seconds)
        if len(ticks) > 2:
            raise asyncio.CancelledError

    async def boom(*args):
        checks.append(args[-1])
        raise RuntimeError("x")

    monkeypatch.setattr(watch, "check", boom)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(watch.run(None, None, clock=lambda: START, sleep=sleep))
    assert ticks == [3600] * 3 and len(checks) == 2


@pytest.mark.parametrize("asked", [False, True])
def test_watch_starts_only_when_asked_and_stops_on_shutdown(tmp_path, monkeypatch, asked):
    from fastapi.testclient import TestClient
    from app import main
    monkeypatch.setenv("FD_DB_PATH", str(tmp_path / "w.db"))
    seen = []

    async def fake(conn, lock):
        seen.append("start")
        try:
            await asyncio.sleep(3600)
        finally:
            seen.append("stop")

    monkeypatch.setattr(watch, "run", fake)
    with TestClient(main.create_app(watch_updater=True) if asked else main.create_app()) as client:
        client.get("/static/style.css")
    assert seen == (["start", "stop"] if asked else [])


@pytest.mark.parametrize("name", ["Alloc", "הקופה", "הקופה המשפחתית של משפחה עם שם ארוך מאוד " * 3])
def test_the_app_name_fits_in_the_notification_header(monkeypatch, name):
    sent = []
    monkeypatch.setenv("FD_NTFY_URL", "https://ntfy.example/topic")
    monkeypatch.setenv("FD_APP_NAME", name)
    monkeypatch.setattr(alerts.urllib.request, "urlopen", lambda req, **k: sent.append(req) or io.BytesIO())
    alerts._push("x")
    title = sent[0].get_header("Title")
    title.encode("latin-1")
    assert "\n" not in title and str(make_header(decode_header(title))) == db.app_name()
    assert title == name or not name.isascii()


@pytest.mark.parametrize("send", ["watch", "daily job"])
def test_a_mistyped_private_address_stays_out_of_the_log(conn, monkeypatch, capsys, send):
    monkeypatch.setenv("FD_NTFY_URL", "ntfy.example/private-topic")  # no https://
    if send == "watch":
        check(conn, START + 27 * HOUR)
    else:
        with db.transaction(conn):
            conn.execute("INSERT INTO alerts (key, kind, message, created_at) VALUES ('k', 'stale', 'm', 'x')")
        monkeypatch.setattr(alerts, "refresh", lambda conn: 0)
        jobs._apply(conn, False, push=True)
    out = "".join(capsys.readouterr())
    assert "ValueError" in out and "private-topic" not in out
