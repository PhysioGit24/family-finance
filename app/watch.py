"""How well the price updater is doing: the share of prices in use that had been fetched by noon UTC.
The app process watches it, since the job can't report its own absence."""
import asyncio
import os
import sys
from datetime import datetime, timedelta, timezone

from . import alerts, sources
from .db import app_name, get_setting, set_setting, transaction

RATE_DAYS = 30
MIN_RATE, MIN_DAYS = 0.98, 7
LATE_AFTER = timedelta(hours=26)
CHECK_SECONDS = 3600
# No names, amounts or providers in these.
MESSAGES = {
    "watch_late_sent": "the price updater hasn't finished a run for over a day.",
    "watch_low_sent": "fewer prices than usual have been updating this month.",
}


def record_run(conn, when: datetime) -> None:
    """Note a finished run. `when` is UTC. Today's row follows the runs until noon, then stands;
    a day whose first run is later keeps what that run had."""
    day = when.date().isoformat()
    used = [f"{r['price_source']} {r['symbol']}" for r in conn.execute(
        "SELECT DISTINCT price_source, symbol FROM accounts WHERE active = 1 AND symbol != ''")
        if r["price_source"] in sources.PRICE_FETCHERS]
    ok = {r["source"] for r in conn.execute("SELECT source FROM source_status WHERE substr(last_ok, 1, 10) = ?", (day,))}
    row = (day, sum(u in ok for u in used), len(used))
    with transaction(conn):
        set_setting(conn, "last_run_at", when.isoformat())
        if when.hour < 12:
            conn.execute("INSERT OR REPLACE INTO price_runs VALUES (?, ?, ?)", row)
        elif conn.execute("SELECT 1 FROM price_runs").fetchone():  # the very first day doesn't count
            conn.execute("INSERT OR IGNORE INTO price_runs VALUES (?, ?, ?)", row)


def rate(conn, when: datetime) -> tuple[float, int] | None:
    """-> (share fetched, days counted) over the last 30 days whose noon has passed, or None.
    A day with no run counts as nothing fetched, out of as many prices as the day before it."""
    rows = {r["day"]: (r["fetched"], r["total"]) for r in conn.execute("SELECT * FROM price_runs")}
    last = when.date() - timedelta(days=0 if when.hour >= 12 else 1)
    if not rows:
        return None
    day, start = datetime.fromisoformat(min(rows)).date(), last - timedelta(days=RATE_DAYS - 1)
    fetched = total = days = known = 0
    while day <= last:
        got, known = rows.get(day.isoformat(), (0, known))
        if day >= start:
            fetched, total, days = fetched + got, total + known, days + 1
        day += timedelta(days=1)
    return (fetched / total, days) if total else None


async def check(conn, lock: asyncio.Lock, started: datetime, when: datetime) -> None:
    """One push when a problem begins, none while it lasts; it re-arms once the problem clears."""
    if not os.environ.get("FD_NTFY_URL"):
        return
    async with lock:
        last = get_setting(conn, "last_run_at")
        measured = rate(conn, when)
        sent = {key: get_setting(conn, key) == "1" for key in MESSAGES}
    wrong = {
        "watch_late_sent": when - (datetime.fromisoformat(last) if last else started) > LATE_AFTER,
        "watch_low_sent": bool(measured) and measured[1] >= MIN_DAYS and measured[0] < MIN_RATE,
    }
    for key, text in MESSAGES.items():
        if wrong[key] == sent[key]:
            continue
        if wrong[key]:
            try:  # off the event loop, holding no lock or transaction
                await asyncio.to_thread(alerts._push, f"{app_name()}: {text}")
            except Exception as exc:  # noqa: BLE001 - tried again next time
                # the text can hold the private address, so only the kind of error is logged
                print(f"updater warning not sent: {type(exc).__name__}", file=sys.stderr)
                continue
        async with lock:
            with transaction(conn):
                set_setting(conn, key, "1" if wrong[key] else "")


async def run(conn, lock: asyncio.Lock, clock=lambda: datetime.now(timezone.utc), sleep=asyncio.sleep) -> None:
    """Sleeps before the first check, so the updater gets to run after the computer was off."""
    started = clock()
    while True:
        await sleep(CHECK_SECONDS)
        try:
            await check(conn, lock, started, clock())
        except Exception as exc:  # noqa: BLE001 - the watch must go on
            print(f"updater watch failed: {exc}", file=sys.stderr)
