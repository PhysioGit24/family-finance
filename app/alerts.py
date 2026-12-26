"""Stale-data and anomaly alerts. Each condition opens one alert (keyed, so it is not
repeated daily) and closes it by itself once the condition clears.

Phone notifications are optional (FD_NTFY_URL, e.g. a self-hosted ntfy topic). They
never contain amounts or account names, only "N new alerts, open the app"."""
import os
import urllib.request
from datetime import date, timedelta
from email.header import Header

from . import backup, estimates, exposure, logic, returns, riseup, sources
from .db import app_name, get_setting, local_mode, now, transaction

STALE_SOURCE_DAYS = 3
STALE_BALANCE_DAYS = 45
STALE_PRICE_DAYS = 10  # longer than any holiday closing
SESSION_DUE_DAY = 5
RISEUP_WARN_DAYS = 5
BACKUP_OLD_DAYS = 2


def evaluate(conn, today: date | None = None) -> dict[str, tuple[str, str]]:
    """-> {key: (kind, message)} for every condition true right now."""
    today = today or date.today()
    found: dict[str, tuple[str, str]] = {}

    # Public data that has not arrived for a few days, said in terms of what it is, never where it comes from.
    status = {s["source"]: (s["last_ok"] or "")[:10] for s in conn.execute("SELECT source, last_ok FROM source_status")}
    old = (today - timedelta(days=STALE_SOURCE_DAYS)).isoformat()

    def failing(label: str) -> bool:
        return label in status and status[label] < old

    def latest(source: str, symbol: str, kind: str) -> str | None:
        return conn.execute("SELECT MAX(date) FROM market_data WHERE source = ? AND symbol = ? AND kind = ?",
                            (source, symbol, kind)).fetchone()[0]

    benchmark = f"yahoo {returns.BENCHMARK_SYMBOL}"
    held = conn.execute("SELECT 1 FROM accounts WHERE active = 1 AND price_source = 'yahoo' AND symbol = ? "
                        "AND COALESCE(shares, 1) > 0", (returns.BENCHMARK_SYMBOL,)).fetchone()
    for key, label, day, have, none in (
        ("fx", "Bank of Israel rates", conn.execute("SELECT MAX(date) FROM fx").fetchone()[0],
         "Exchange rates are from {}.", "Exchange rates haven't arrived yet."),
        ("cpi", "CBS consumer price index", latest("cbs", "120010", "cpi"),
         "The consumer price index is from {}.", "The consumer price index hasn't arrived yet."),
        ("benchmark", None if held else benchmark, latest("yahoo", returns.BENCHMARK_SYMBOL, "price"),
         "The S&P 500 comparison is from {}.", "The S&P 500 comparison has no prices yet."),
        ("funds", "TASE fund list", status.get("TASE fund list"),
         "The fund search list is from {}.", "The fund search list hasn't arrived yet."),
    ):
        if failing(label):
            found[f"data:{key}"] = ("stale", have.format(logic.fmt_date_label(day)) if day else none)

    # One alert per fund: it can't be fetched, or the source answers with an old price, or never had one.
    recent_price = (today - timedelta(days=STALE_PRICE_DAYS)).isoformat()
    for acc in conn.execute("SELECT MIN(id) id, name, price_source, symbol FROM accounts WHERE active = 1 AND symbol != '' "
                            "AND price_source != '' AND COALESCE(shares, 1) > 0 GROUP BY price_source, symbol"):
        label = f"{acc['price_source']} {acc['symbol']}"
        priced = acc["price_source"] in sources.PRICE_FETCHERS
        day = latest(acc["price_source"], acc["symbol"], "price" if priced else "monthly_return")
        message = None
        if not priced:
            if failing(label):
                message = (f"{acc['name']}'s returns are from {logic.fmt_date_label(day)}." if day
                           else f"No returns found for {acc['name']}. Check its number.")
        elif not day and label not in status:  # added since the last price run
            message = (f"{acc['name']}'s price arrives the next time you open the app online." if local_mode()
                       else f"Prices arrive overnight for {acc['name']}.")
        elif not day:
            message = f"No price found for {acc['name']}. Check its number or ticker."
        elif day[:10] < recent_price or (failing(label) and day[:10] < old):
            message = f"{acc['name']}'s price is from {logic.fmt_date_label(day)}."
        if message:
            found[f"price:{acc['id']}"] = ("stale", message)

    # A balance nobody has entered for a while. A shares-tracked fund is designed to
    # go untouched for months between buys/sells - its freshness is covered by the
    # stale-source check above instead, so it's excluded here.
    latest = logic.latest_balances(conn)
    follows = estimates.all_estimates(conn)
    split = {h["account_id"] for h in conn.execute("SELECT account_id FROM holdings WHERE active = 1")}
    recent = (today - timedelta(days=STALE_BALANCE_DAYS)).isoformat()
    for acc in conn.execute("SELECT * FROM accounts WHERE active = 1"):
        if acc["shares"] is not None or (acc["id"] in split and acc["id"] not in latest):
            continue
        if acc["price_source"] in sources.PRICE_FETCHERS and acc["id"] in follows and follows[acc["id"]].as_of >= recent:
            continue  # its value follows the daily price from the balance typed
        snap = latest.get(acc["id"])
        if not snap:
            found[f"balance:{acc['id']}"] = ("stale", f"{acc['name']} has no balance yet.")
        elif date.fromisoformat(snap["date"]) < today - timedelta(days=STALE_BALANCE_DAYS):
            found[f"balance:{acc['id']}"] = ("stale", f"{acc['name']} was last updated on {logic.fmt_date_label(snap['date'])}.")

    # Last month's session not approved by the 5th.
    if today.day >= SESSION_DUE_DAY:
        prev = (today.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
        row = conn.execute("SELECT status FROM sessions WHERE month = ?", (prev,)).fetchone()
        since = get_setting(conn, "setup_done") or conn.execute("SELECT MIN(created_at) FROM users").fetchone()[0] or ""
        set_up_since = since[:7] > prev  # a new household had no session then
        if not set_up_since and (not row or row["status"] != "approved"):
            found[f"session:{prev}"] = ("stale", f"{logic.fmt_month_label(prev, short=True)}'s session isn't approved yet.")

    # Sharp moves in an estimate since the last daily run.
    threshold = float(get_setting(conn, "anomaly_pct") or 5)
    for e in estimates.all_estimates(conn).values():
        prev = conn.execute(
            "SELECT balance, date FROM snapshots WHERE account_id = ? AND kind = 'estimated' AND date < ? "
            "ORDER BY date DESC, id DESC LIMIT 1",
            (e.account_id, today.isoformat()),
        ).fetchone()
        if prev and prev["balance"]:
            move = (e.value / prev["balance"] - 1) * 100
            if abs(move) >= threshold:
                name = conn.execute("SELECT name FROM accounts WHERE id = ?", (e.account_id,)).fetchone()["name"]
                found[f"move:{e.account_id}:{today.isoformat()}"] = (
                    "anomaly", f"{name} moved {logic.fmt_pct(move)} since {logic.fmt_date_label(prev['date'])} (estimate).",
                )
    # One tagged market is carrying most of the money - no amounts, just the share.
    share = exposure.max_market_share(conn, include_pension=True)
    threshold = float(get_setting(conn, "exposure_max_pct") or 70)
    if share and share[1] > threshold:
        market, pct = share
        found["exposure:concentration"] = (
            "stale", f"{market} is {pct:.0f}% of your money, "
            f"above your {threshold:g}% setting.",
        )

    # RiseUp's code stops working after a while; say so a few days ahead.
    row = conn.execute("SELECT connected_at FROM riseup_connection").fetchone()
    if row:
        expires = date.fromisoformat(row["connected_at"][:10]) + timedelta(days=riseup.TOKEN_DAYS)
        if today >= expires:  # its own key, so it notifies again
            found["riseup:expired"] = ("stale", "The RiseUp connection has expired.")
        elif today >= expires - timedelta(days=RISEUP_WARN_DAYS):
            found["riseup:expiring"] = (
                "stale", f"The RiseUp connection expires on {logic.fmt_date_label(expires.isoformat())}.")

    if not local_mode():
        last = backup.last_good(conn)[:10]
        since = (today - timedelta(days=BACKUP_OLD_DAYS)).isoformat()
        if last:
            if last < since:
                found["backup:old"] = ("stale", f"The last good backup is from {logic.fmt_date_label(last)}.")
        elif (conn.execute("SELECT MIN(created_at) FROM users").fetchone()[0] or since)[:10] < since:
            found["backup:old"] = ("stale", "There is no backup yet.")
        if get_setting(conn, "backup_last_error"):
            found["backup:failed"] = ("stale", "The latest backup didn't work. It is tried again every hour.")
        if backup.disk_low():
            found["backup:disk"] = ("stale", "The disk that holds your data or backups is almost full.")

    return found


def refresh(conn, today: date | None = None) -> int:
    """Open new alerts, close cleared ones. Returns the number of new alerts."""
    found = evaluate(conn, today)
    new = 0
    with transaction(conn):
        open_rows = {r["key"]: r for r in conn.execute("SELECT * FROM alerts WHERE resolved_at IS NULL")}
        for key, (kind, message) in found.items():
            if key in open_rows:
                conn.execute("UPDATE alerts SET message = ? WHERE key = ?", (message, key))
            else:
                conn.execute(
                    "INSERT INTO alerts (id, key, kind, message, created_at) VALUES (new_id(), ?, ?, ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET message = excluded.message, resolved_at = NULL, "
                    "created_at = excluded.created_at, "
                    # a move's key is dated, so reopening it is the same day's news: don't push it twice
                    "notified = CASE WHEN alerts.kind = 'anomaly' THEN alerts.notified ELSE 0 END",
                    (key, kind, message, now()),
                )
                new += 1
        for key in set(open_rows) - set(found):
            conn.execute("UPDATE alerts SET resolved_at = ? WHERE key = ?", (now(), key))
    return new


def _href(key: str) -> str:
    kind, _, rest = key.partition(":")
    if kind == "session":
        return f"/session/{rest}"
    if kind == "balance":
        return "/session?step=balances"
    if kind in ("move", "price"):
        return f"/accounts/{rest.split(':')[0]}/edit"
    if kind == "exposure":
        return "/exposure"
    if kind == "riseup":
        return "/settings/riseup"
    if kind == "backup":
        return "/settings#backups"
    return ""  # public data that is late: nothing for the reader to fix


def display(conn, today: date | None = None) -> list[dict]:
    """What needs attention right now, for the overview, each linking to where it's fixed. Stale balances
    are one line however many funds there are, since one monthly session fixes them all."""
    out, stale = [], []
    for key, (kind, message) in sorted(evaluate(conn, today).items(), key=lambda a: a[1][0]):
        (stale if key.startswith("balance:") else out).append({"kind": kind, "message": message, "href": _href(key), "key": key})
    if len(stale) == 1:
        out += stale
    elif stale:
        names = [conn.execute("SELECT name FROM accounts WHERE id = ?", (int(a["key"].split(":")[1]),)).fetchone()
                 for a in stale]
        names = [n["name"] for n in names if n]
        listed = ", ".join(names[:-1]) + f" and {names[-1]}" if len(names) > 1 else "".join(names)
        out.append({"kind": "stale", "href": "/session?step=balances",
                    "message": f"{len(stale)} balances need updating: {listed}."})
    for r in conn.execute("SELECT DISTINCT name FROM accounts"):
        for a in out:
            a["message"] = logic.isolate(a["message"], r["name"])
    return out


def _push(text: str) -> None:
    title = app_name()
    if not title.isascii():  # a header can't carry Hebrew; ntfy reads the RFC 2047 form
        title = Header(title, "utf-8").encode(maxlinelen=0)
    req = urllib.request.Request(os.environ["FD_NTFY_URL"], data=text.encode(), method="POST", headers={"Title": title})
    if token := os.environ.get("FD_NTFY_TOKEN"):
        req.add_header("Authorization", f"Bearer {token}")
    urllib.request.urlopen(req, timeout=5).read()


def ping(message: str) -> bool:
    """One phone notification right away (FD_NTFY_URL), e.g. "a passkey was added".
    No amounts or account names. Never raises: a missed ping must not break a save."""
    if not os.environ.get("FD_NTFY_URL"):
        return False
    try:
        _push(message)
    except Exception:  # noqa: BLE001 - best effort
        return False
    return True


def notify(conn) -> bool:
    pending = conn.execute("SELECT COUNT(*) c FROM alerts WHERE resolved_at IS NULL AND notified = 0").fetchone()["c"]
    if not os.environ.get("FD_NTFY_URL") or not pending:
        return False
    _push(f"{app_name()}: {pending} new alert{'s' if pending > 1 else ''}. Open the app to see {'them' if pending > 1 else 'it'}.")
    with transaction(conn):
        conn.execute("UPDATE alerts SET notified = 1 WHERE resolved_at IS NULL")
    return True
