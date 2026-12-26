"""Daily job: fetch public market data, record today's estimates, refresh alerts.

    docker compose exec -T app python -m app.jobs daily         (first run of a UTC day does everything,
                                                               later ones only retry what failed)
    docker compose exec -T app python -m app.jobs daily --full
    docker compose exec -T app python -m app.jobs check-sources
"""
import argparse
import sys
from datetime import date, datetime, timedelta, timezone

from . import (alerts, backup, db, estimates, funds_list, gains, logic, lookup, portfolio, returns, sources, tax, track_list,
               watch)
from .db import audit, get_setting, now, set_setting, transaction


def _status(conn, source: str, error: str | None) -> None:
    with transaction(conn):
        conn.execute("INSERT OR IGNORE INTO source_status (source) VALUES (?)", (source,))
        if error:
            conn.execute("UPDATE source_status SET last_try = ?, last_error = ? WHERE source = ?", (now(), error, source))
        else:
            conn.execute(
                "UPDATE source_status SET last_try = ?, last_ok = ?, last_error = NULL WHERE source = ?",
                (now(), now(), source),
            )


def _ok_since(conn, day: str) -> set[str]:
    """The sources that have answered on this UTC day or later."""
    return {r["source"] for r in conn.execute("SELECT source FROM source_status WHERE substr(last_ok, 1, 10) >= ?", (day,))}


def update_fx(conn, done=frozenset()) -> None:
    if "Bank of Israel rates" in done:
        return
    try:
        rows = sources.fetch_fx()
    except (sources.SourceError, ValueError) as exc:
        return _status(conn, "Bank of Israel rates", str(exc))
    with transaction(conn):
        conn.executemany("INSERT OR REPLACE INTO fx (date, currency, rate) VALUES (?, ?, ?)", rows)
    _status(conn, "Bank of Israel rates", None)


def update_purchase_rates(conn) -> None:
    for row in conn.execute("SELECT id FROM accounts WHERE active = 1").fetchall():
        tax.fetch_purchase_rate(conn, row["id"])


def update_cpi(conn, done=frozenset()) -> None:
    if "CBS consumer price index" in done:
        return
    try:
        rows = sources.fetch_cbs_cpi()
    except (sources.SourceError, ValueError) as exc:
        return _status(conn, "CBS consumer price index", str(exc))
    lookup.cache_rows(conn, "cbs", "120010", "cpi", "", rows)
    _status(conn, "CBS consumer price index", None)


def _prices(conn, source: str, symbol: str, fetch_name: str):
    try:
        return getattr(sources, fetch_name)(symbol)
    except sources.SourceError as exc:
        listed = source == "maya" and conn.execute(
            "SELECT symbol_en FROM fund_list WHERE number = ? AND symbol_en != ''", (symbol,)).fetchone()
        if not listed:
            raise
        try:
            return sources.fetch_yahoo_tase(listed["symbol_en"])
        except sources.SourceError as backup:
            raise sources.SourceError(f"{exc}; {backup}")


def update_accounts(conn, done=frozenset()) -> None:
    """Every fund's prices or returns, and the S&P 500's, which app/returns.py compares with."""
    in_use = {tuple(r) for r in conn.execute(
        "SELECT DISTINCT price_source, symbol FROM accounts WHERE active = 1 AND price_source != '' AND symbol != ''")}
    for source, symbol in sorted(in_use | {("yahoo", returns.BENCHMARK_SYMBOL)}):
        label = f"{source} {symbol}"
        if label in done:
            continue
        try:
            fetch_name = sources.PRICE_FETCHERS.get(source)
            if fetch_name:
                currency, rows = _prices(conn, source, symbol, fetch_name)
                kind = "price"
            else:
                currency, rows, kind = "", sources.fetch_fund_returns(source, symbol), "monthly_return"
            lookup.cache_rows(conn, source, symbol, kind, currency, rows)
        except (sources.SourceError, ValueError) as exc:
            _status(conn, label, str(exc))
            continue
        _status(conn, label, None)


START_PRICE_DAYS = 10


def fill_start_prices(conn) -> None:
    """A fund with a typed balance and no units follows its price from the day the balance
    was typed, so it needs that day's price too. The regular history only goes back a few
    weeks on TASE and is weekly on Yahoo; without this the fund would silently stand still."""
    latest = logic.latest_balances(conn)
    for acc in conn.execute("SELECT * FROM accounts WHERE active = 1 AND shares IS NULL AND symbol != ''").fetchall():
        snap = latest.get(acc["id"])
        if acc["price_source"] not in sources.PRICE_FETCHERS or not snap or "id" not in snap or not snap["balance"]:
            continue
        day = snap["date"][:10]
        near = (date.fromisoformat(day) - timedelta(days=START_PRICE_DAYS)).isoformat()
        if conn.execute("SELECT 1 FROM market_data WHERE source = ? AND symbol = ? AND kind = 'price' AND date BETWEEN ? AND ?",
                        (acc["price_source"], acc["symbol"], near, day)).fetchone():
            continue
        try:
            currency, price = sources.fetch_price_on(acc["price_source"], acc["symbol"], day)
            lookup.cache_rows(conn, acc["price_source"], acc["symbol"], "price", currency, [(day, price)])
        except (sources.SourceError, ValueError) as exc:
            print(f"no price for {acc['symbol']} on {day}: {exc}", file=sys.stderr)
            continue


def adopt_sources(conn) -> None:
    """Once, on a phone that just got prices: funds typed by number or ticker before then get
    the source it implies. They keep their balance and follow the price from its day."""
    if get_setting(conn, "sources_adopted"):
        return
    with transaction(conn):
        for acc in conn.execute("SELECT id, symbol, bucket FROM accounts WHERE price_source = '' AND symbol != ''").fetchall():
            tracked = acc["bucket"] in ("pension", "hishtalmut")  # no tickers there, so a word is a name
            if not lookup.LOOKUP_LIKE.fullmatch(acc["symbol"]) or (tracked and not acc["symbol"].isdigit()):
                continue
            source = lookup.infer_source(acc["symbol"], acc["bucket"])
            conn.execute("UPDATE accounts SET price_source = ? WHERE id = ?", (source, acc["id"]))
            audit(conn, "daily job", "price_source_filled", {"symbol": acc["symbol"], "source": source})
        set_setting(conn, "sources_adopted", "1")


def set_quoted_currencies(conn) -> None:
    """A ticker saved before its first price (adopted, offline, or during an outage) says ILS, which would link its tax to the CPI."""
    with transaction(conn):
        for acc in conn.execute("SELECT id, symbol FROM accounts WHERE price_source = 'yahoo' AND currency = 'ILS'").fetchall():
            row = estimates._price(conn, "yahoo", acc["symbol"])
            currency = row and estimates.in_major_units(row["currency"] or "ILS", 0)[0]
            if currency and currency != "ILS":
                conn.execute("UPDATE accounts SET currency = ? WHERE id = ?", (currency, acc["id"]))
                audit(conn, "daily job", "currency_filled", {"symbol": acc["symbol"], "currency": currency})


def value_new_units(conn) -> None:
    """A fund added by units while no price could be had has no balance yet; its first price gives it one."""
    with transaction(conn):
        for acc in conn.execute("SELECT * FROM accounts WHERE active = 1 AND shares > 0 AND NOT EXISTS "
                                "(SELECT 1 FROM snapshots WHERE account_id = accounts.id) AND NOT EXISTS "
                                "(SELECT 1 FROM holdings WHERE account_id = accounts.id AND active = 1)").fetchall():
            price = portfolio.market_price(conn, acc)
            if price:
                logic.record_balance(conn, acc["id"], round(acc["shares"] * price))
                gains.follow_units(conn, acc["id"])


def fill_missing_names(conn) -> int:
    """A fund added while its lookup failed is named after its number or ticker ("1183441",
    "TASE 1183441"). Look those up again; a name someone typed is never touched."""
    n = 0
    for table in ("accounts", "holdings"):
        for r in conn.execute(f"SELECT id, name, symbol FROM {table} WHERE active = 1 AND symbol != ''").fetchall():
            if r["name"].strip().upper() not in ("", r["symbol"].upper(), f"TASE {r['symbol']}".upper()):
                continue
            found = lookup.lookup(conn, r["symbol"])  # finds Hishtalmut and pension numbers too
            name = (found.get("name") or "").strip() if found["found"] else ""
            if name and name.upper() != r["symbol"].upper():
                with transaction(conn):
                    conn.execute(f"UPDATE {table} SET name = ? WHERE id = ?", (name, r["id"]))
                    audit(conn, "daily job", "fund_name_filled", {"symbol": r["symbol"], "name": name})
                n += 1
    return n


def record_estimates(conn, today: date | None = None) -> int:
    today = (today or date.today()).isoformat()
    n = 0
    with transaction(conn):
        for e in estimates.all_estimates(conn).values():
            newest = conn.execute(
                "SELECT balance FROM snapshots WHERE account_id = ? AND kind = 'estimated' AND date = ? ORDER BY id DESC LIMIT 1",
                (e.account_id, today),
            ).fetchone()
            # a retry may correct today's estimate: snapshots are append-only, so the newest counts
            if (newest["balance"] if newest else e.entered) != e.value:
                conn.execute(
                    "INSERT INTO snapshots (id, account_id, date, balance, kind, created_at) VALUES (new_id(), ?, ?, ?, 'estimated', ?)",
                    (e.account_id, today, e.value, now()),
                )
                n += 1
    return n


def update_tracks(conn, only=track_list.SOURCES) -> None:
    for source in only:
        if not track_list.due(conn, source):
            continue
        label = f"{source} track list"
        try:
            if not track_list.refresh(conn, source):
                raise sources.SourceError(f"{label}: empty or cut off")
            _status(conn, label, None)
        except Exception as exc:  # the search keeps the old list
            print(f"{label} failed: {exc}", file=sys.stderr)
            _status(conn, label, str(exc))


def update_fund_list(conn, done=frozenset()) -> None:
    if "TASE fund list" in done:
        return
    week_ago = (datetime.fromisoformat(now()) - timedelta(days=7)).date().isoformat()
    if db.local_mode() and "TASE fund list" in _ok_since(conn, week_ago):
        return  # megabytes over a phone's connection, and it changes slowly
    try:
        if not funds_list.refresh(conn):
            raise sources.SourceError("TASE fund list: empty")
        _status(conn, "TASE fund list", None)
    except Exception as exc:  # the dropdown keeps the old list
        print(f"TASE fund list failed: {exc}", file=sys.stderr)
        _status(conn, "TASE fund list", str(exc))


FULL_RUN_HOUR = 5


def daily(conn, full: bool = False) -> None:
    """The first run of a UTC day from FULL_RUN_HOUR does everything, as does a new install's first one.
    Before that hour a run is full only if a whole day was missed (on the phone: whenever today has none).
    The others fetch only what hasn't answered since then, and touch alerts and estimates only if
    something new arrived. Before that hour nothing is pushed, except by a new install or --full:
    it is night in Israel.
    The phone leaves out the fund fees (hundreds of requests) and brings the lists on their own."""
    phone = db.local_mode()
    backup_changed = not phone and backup.run_daily(conn)  # first: a failing source can't delay it
    stamp = now()
    day, night = stamp[:10], datetime.fromisoformat(stamp).hour < FULL_RUN_HOUR
    last = get_setting(conn, "full_run_day")
    forced = full or not last
    # the phone pushes nothing, and may only ever be opened early in the morning
    missed = phone or (date.fromisoformat(day) - date.fromisoformat(last or day)).days > 1
    full = forced or (last != day and (not night or missed))
    since = day if full else last
    done = frozenset() if full else frozenset(_ok_since(conn, since))
    if phone and db.prices_on():
        adopt_sources(conn)
    update_fx(conn, done)
    update_cpi(conn, done)
    if not phone:
        update_fund_list(conn, done)  # first: the TASE backup reads its tickers
    update_accounts(conn, done)
    if full:
        update_purchase_rates(conn)
        if not phone:
            try:
                funds_list.refresh_fees(conn)
            except Exception as exc:
                print(f"fund fees failed: {exc}", file=sys.stderr)
    if not phone:
        update_tracks(conn)
    if full or backup_changed or _ok_since(conn, since) - done:
        _apply(conn, full, push=forced or not night)
    if full:  # only now, so a run that crashed is repeated in full
        with transaction(conn):
            set_setting(conn, "full_run_day", day)
    watch.record_run(conn, datetime.fromisoformat(now()))


def _apply(conn, full: bool, push: bool) -> None:
    set_quoted_currencies(conn)  # first: following units needs it
    value_new_units(conn)
    fill_start_prices(conn)
    if full:
        fill_missing_names(conn)
    new = alerts.refresh(conn)  # before recording, so moves compare against yesterday
    recorded = record_estimates(conn)
    try:
        sent = push and alerts.notify(conn)
    except Exception as exc:  # a failed notification must not fail the job
        sent = False
        # the text can hold the private address, so only the kind of error is logged
        print(f"notification failed: {type(exc).__name__}", file=sys.stderr)
    print(f"daily job: {recorded} estimates recorded, {new} new alerts, notification {'sent' if sent else 'not sent'}")


def check_sources(conn) -> int:
    failures = 0
    def check(label, fn):
        nonlocal failures
        try:
            print(f"OK    {label}: {fn()}")
        except Exception as exc:
            failures += 1
            print(f"FAIL  {label}: {exc}")
    check("Bank of Israel rates", lambda: f"{len(sources.fetch_fx())} currencies")
    check("CBS consumer price index", lambda: f"{len(sources.fetch_cbs_cpi())} months")
    check(f"S&P 500 benchmark ({returns.BENCHMARK_SYMBOL})",
          lambda: "latest %s %.2f %s" % (lambda c, r: (r[-1][0], r[-1][1], c))(*sources.fetch_price(returns.BENCHMARK_SYMBOL)))
    check("Gemel-Net dataset", lambda: sources.resource_ids("gemelnet")[0])
    check("Pensia-Net dataset", lambda: sources.resource_ids("pensianet")[0])
    for acc in conn.execute("SELECT * FROM accounts WHERE active = 1 AND price_source != '' AND symbol != ''"):
        fetch_name = sources.PRICE_FETCHERS.get(acc["price_source"])
        if fetch_name:
            check(f"{acc['name']} ({acc['symbol']})", lambda a=acc, fn=fetch_name: "latest %s %.2f %s" % (
                lambda c, r: (r[-1][0], r[-1][1], c))(*getattr(sources, fn)(a["symbol"])))
        else:
            check(f"{acc['name']} (fund {acc['symbol']})",
                  lambda a=acc: "latest month %s: %.2f%%" % sources.fetch_fund_returns(a["price_source"], a["symbol"])[-1])
    measured = watch.rate(conn, datetime.now(timezone.utc))
    print("30-day price rate: " + ("%.1f%% over %d days" % (measured[0] * 100, measured[1]) if measured else "no data yet"))
    return failures


def main(argv=None):
    p = argparse.ArgumentParser(prog="python -m app.jobs")
    p.add_argument("command", choices=["daily", "check-sources"])
    p.add_argument("--full", action="store_true", help="daily: fetch everything again")
    args = p.parse_args(argv)
    conn = db.connect()
    db.init(conn)
    if args.command == "daily":
        daily(conn, args.full)
    else:
        sys.exit(1 if check_sources(conn) else 0)


if __name__ == "__main__":
    main()
