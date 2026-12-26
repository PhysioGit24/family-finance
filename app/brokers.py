"""Broker file import: stdlib xlsx reader, parsing, FIFO and saving."""
import io
import json
import math
import re
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, timedelta
from urllib.parse import urlencode

from fastapi import Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from . import estimates, logic, setup, sources
from .db import audit, get_setting, local_mode, prices_on, now, set_setting, transaction
import zipfile
import xml.etree.ElementTree as ET

_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_RNS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_MAX_MEMBER = 20 * 1024 * 1024


class BrokerFileError(ValueError):
    pass


def _col_index(ref: str) -> int:
    n = 0
    for ch in re.match(r"[A-Z]+", ref).group():
        n = n * 26 + ord(ch) - 64
    return n - 1


def read_xlsx(data: bytes) -> list[list[str]]:
    """First sheet as rows of cell texts; empty cells are ''."""
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise BrokerFileError("This is not an Excel (.xlsx) file.") from None
    with z:
        if any(i.file_size > _MAX_MEMBER for i in z.infolist()):
            raise BrokerFileError("The file is too large to read.")
        names = set(z.namelist())
        if "xl/workbook.xml" not in names:
            raise BrokerFileError("This is not an Excel (.xlsx) file.")
        try:
            path = "xl/worksheets/sheet1.xml"
            if "xl/_rels/workbook.xml.rels" in names:
                sheet = ET.fromstring(z.read("xl/workbook.xml")).find(f"{_NS}sheets/{_NS}sheet")
                rid = sheet.get(f"{_RNS}id") if sheet is not None else None
                for rel in ET.fromstring(z.read("xl/_rels/workbook.xml.rels")):
                    if rel.get("Id") == rid:
                        t = rel.get("Target").lstrip("/")
                        path = t if t.startswith("xl/") else "xl/" + t
            strings = []
            if "xl/sharedStrings.xml" in names:
                for si in ET.fromstring(z.read("xl/sharedStrings.xml")):
                    strings.append("".join(t.text or "" for t in si.iter(f"{_NS}t")))
            rows = []
            for row in ET.fromstring(z.read(path)).iter(f"{_NS}row"):
                cells = []
                for c in row.iter(f"{_NS}c"):
                    i = _col_index(c.get("r"))
                    cells += [""] * (i + 1 - len(cells))
                    if c.get("t") == "inlineStr":
                        cells[i] = "".join(t.text or "" for t in c.iter(f"{_NS}t"))
                    else:
                        v = c.findtext(f"{_NS}v") or ""
                        cells[i] = strings[int(v)] if c.get("t") == "s" and v else v
                rows.append(cells)
            return rows
        except (KeyError, ET.ParseError, ValueError, TypeError, AttributeError, IndexError):
            raise BrokerFileError("This Excel file could not be read.") from None


@dataclass
class Trade:
    symbol: str
    name: str
    date: str  # ISO
    action: str  # "buy" | "sell"
    units: float | None  # None: not in the file and no price to estimate it from
    amount: int  # agorot (cents of `currency`), positive, commission not included
    fee: int  # same, positive
    currency: str = "ILS"
    uncertain: bool = False  # units estimated, and no price of that day fits the amount
    rate: float | None = 1.0  # shekels per unit of `currency` that day; None when unknown


@dataclass
class Held:
    symbol: str
    name: str
    units: float
    price: int  # agorot per unit
    cost_price: int  # agorot per unit
    value: int  # agorot


BROKERS = {
    "excellence": {
        "name": "Excellence",
        "transactions": {"name": "שם נייר", "symbol": "מספר נייר", "action": "פעולה", "date": "תאריך נכונות",
                         "units": "כמות", "rate": "שער המרה", "amount": "שווי כולל בשקלים", "fee": "עמלה"},
        "holdings": {"name": "שם נייר", "symbol": "מספר נייר", "price": "שער אחרון", "units": "כמות בתיק",
                     "value": "שווי אחזקה (₪)", "cost_price": "שער עלות"},
        "buy": {"ק/רצף"},
        "sell": {"מ/רצף"},
        "skip_symbols": {"9993983"},  # מגן מס
        "howto": [
            'Transactions: in Excellence\'s trading system open "תנועות היסטוריות" (historical transactions), set the start date to the day the account opened, and export to Excel.',
            'Holdings (optional): open "יתרות מקוונות" (online balances) and export to Excel.',
            "Free cash is worked out from the transactions file, so it is only right when the file starts on the day the account opened.",
            "The account number at the top of the files is never read or saved.",
        ],
    },
    "psagot": {
        "name": "Psagot",
        "transactions": {"name": "Name", "symbol": "Symbol", "action": "Action type", "amount": "Total value",
                         "fee": "Commission", "currency": "Currency", "date": "Date"},
        "buy": {"Buy"},
        "sell": {"Sell"},
        "skip_symbols": set(),
        "howto": [
            "In Psagot open the account's History, set the start date to the day the account opened, and export to Excel. Attach only this file.",
            "The file has no units, so they are estimated from each day's closing price.",
        ],
    },
}


def _num(s: str) -> float:
    n = float(s.replace(",", "").strip() or 0)
    if not math.isfinite(n):
        raise ValueError(s)
    return n


def _agorot(s: str) -> int:
    return round(_num(s) * 100)


def _table(rows, cols: dict, kind: str):
    """Find the header row; return (column index per field, the rows below it)."""
    for i, row in enumerate(rows):
        cells = [" ".join(c.split()) for c in row]
        heads = {f: " ".join(h.split()) for f, h in cols.items()}
        if all(h in cells for h in heads.values()):
            idx = {f: cells.index(h) for f, h in heads.items()}
            return idx, rows[i + 1:]
    raise BrokerFileError(f"This is not the {kind} file: its column headings were not found.")


def parse_transactions(rows, broker: str):
    """Trades, skipped count per action label, earliest date in the file, and the free cash
    (agorot) the file adds up to: buys and sells with fees, every other ILS row by its own sign.
    A file with no units column (Psagot) leaves units None and gives no cash."""
    b = BROKERS[broker]
    idx, body = _table(rows, b["transactions"], "transactions")
    trades, skipped, cash = [], {}, 0
    has_units = "units" in b["transactions"]
    for row in body:
        row = row + [""] * (max(idx.values()) + 1 - len(row))
        g = {f: row[i].strip() for f, i in idx.items()}
        if not g["symbol"] and not g["action"]:
            continue
        action = g["action"]
        if g["symbol"] in b["skip_symbols"]:
            action = "מגן מס"
        kind = "buy" if action in b["buy"] else "sell" if action in b["sell"] else None
        if kind is None:
            skipped[action] = skipped.get(action, 0) + 1
            if not has_units:
                continue
            try:
                if not g["rate"] or _num(g["rate"]) == 1:
                    cash += _agorot(g["amount"])
            except ValueError:
                raise BrokerFileError("A row in the transactions file could not be read.") from None
            continue
        try:
            if has_units and _num(g["rate"]) != 1:
                skipped["foreign currency"] = skipped.get("foreign currency", 0) + 1
                continue
            day = datetime.strptime(g["date"], "%d/%m/%Y").date().isoformat()
            trades.append(Trade(g["symbol"], g["name"], day, kind, abs(_num(g["units"])) if has_units else None,
                                abs(_agorot(g["amount"])), abs(_agorot(g["fee"])), g.get("currency", "ILS")))
            t = trades[-1]
            cash += -(t.amount + t.fee) if kind == "buy" else t.amount - t.fee
        except ValueError:
            raise BrokerFileError("A row in the transactions file could not be read.") from None
    return trades, skipped, min((t.date for t in trades), default=None), cash if has_units else None


def parse_holdings(rows, broker: str) -> dict[str, Held]:
    """Holdings keyed by TASE number."""
    if "holdings" not in BROKERS[broker]:
        raise BrokerFileError("For this broker attach only the transactions file.")
    idx, body = _table(rows, BROKERS[broker]["holdings"], "holdings")
    out = {}
    for row in body:
        row = row + [""] * (max(idx.values()) + 1 - len(row))
        g = {f: row[i].strip() for f, i in idx.items()}
        if not g["symbol"]:
            continue
        try:
            out[g["symbol"]] = Held(g["symbol"], g["name"], _num(g["units"]), round(_num(g["price"])),
                                    round(_num(g["cost_price"])), _agorot(g["value"]))
        except ValueError:
            raise BrokerFileError("A row in the holdings file could not be read.") from None
    return out


@dataclass
class Lot:
    date: str
    units: float
    cost: int  # agorot, fee included
    estimated: bool


@dataclass
class FundPlan:
    symbol: str
    name: str
    trades: list
    lots: list
    units: float
    cost: int
    value: int | None
    flags: list


def held_lots(trades: list[Trade]) -> list[Lot]:
    """Purchases still held: each sell takes units from the oldest lots first."""
    lots = []
    for t in sorted(trades, key=lambda t: (t.date, t.action == "sell")):
        if t.action == "buy":
            if t.units:
                lots.append(Lot(t.date, t.units, t.amount + t.fee, False))
            elif lots:  # a buy corrected down to no units: the money paid stays
                lots[-1].cost += t.amount + t.fee
            continue
        left = t.units
        while left > 1e-9 and lots:
            lot = lots[0]
            take = min(left, lot.units)
            lot.cost -= round(lot.cost * take / lot.units)
            lot.units -= take
            left -= take
            if lot.units <= 1e-9:
                lots.pop(0)
    return lots


def estimate_units(trades: list[Trade], price=None) -> None:
    """Fill in missing units: the whole number whose price per unit falls inside that day's
    range, nearest to the amount over the close when several do (or none does)."""
    price = price or sources.fetch_range_on
    days = {}
    for t in trades:
        if t.units is not None:
            continue
        if (t.symbol, t.date) not in days:
            try:
                days[t.symbol, t.date] = price("maya" if t.symbol.isdigit() else "yahoo", t.symbol, t.date)
            except (sources.SourceError, ValueError):
                days[t.symbol, t.date] = None
        found = days[t.symbol, t.date]
        if not found or found[0] != t.currency or found[1] <= 0:
            continue
        _, close, low, high = found
        amount = t.amount / 100
        n = round(amount / close)
        if low and high:
            # the slack is for Yahoo's float noise (99.9999923 for 100)
            first, last = max(1, math.ceil(amount / high - 1e-4)), math.floor(amount / low + 1e-4)
            if first <= last:
                n = min(max(n, first), last)
            else:
                t.uncertain = True
        t.units = n or None  # 0 units is no estimate either


def add_rates(trades: list[Trade], fx=None) -> None:
    """The Bank of Israel rate of each foreign trade's day."""
    fx = fx or sources.fetch_fx_on
    rates = {}
    for t in trades:
        if t.currency == "ILS":
            continue
        if (t.currency, t.date) not in rates:
            try:
                rates[t.currency, t.date] = fx(t.currency, t.date)
            except (sources.SourceError, ValueError):
                rates[t.currency, t.date] = None
        t.rate = rates[t.currency, t.date]


def shekel_lots(trades: list[Trade]) -> list[Lot]:
    """held_lots with every trade's money in shekels at its own day's rate."""
    return held_lots([replace(t, amount=round(t.amount * t.rate), fee=round(t.fee * t.rate), currency="ILS")
                      for t in trades])


def saveable(trades: list[Trade]) -> bool:
    """Unknown units, a missing rate or two currencies must never reach the database."""
    return len({t.currency for t in trades}) <= 1 and all(t.units is not None and t.rate is not None for t in trades)


def combine(trades, holdings, first_date) -> list[FundPlan]:
    """One plan per fund from the trades and (optionally) the holdings file."""
    by = {}
    for t in trades:
        by.setdefault(t.symbol, []).append(t)
    for sym in holdings or {}:
        by.setdefault(sym, [])
    before = (date.fromisoformat(first_date) if first_date else date.today()) - timedelta(days=1)
    plans = []
    for sym, ts in by.items():
        held = (holdings or {}).get(sym)
        unknown = sorted({t.date for t in ts if t.units is None})
        lots, flags = [] if unknown else held_lots(ts), [f"no price found for {d}, try again later" for d in unknown]
        flags += [f"units uncertain for {d}" for d in sorted({t.date for t in ts if t.uncertain})]
        flags += [f"no exchange rate found for {d}, try again later" for d in sorted({t.date for t in ts if t.rate is None})]
        if not unknown and sum(t.units for t in ts if t.action == "sell") > sum(t.units for t in ts if t.action == "buy") + 1e-9:
            flags.append("sells exceed the purchases in the file")
        if holdings is not None:
            have = sum(lot.units for lot in lots)
            gap = (held.units if held else 0) - have
            if gap > 1e-9:
                cost = round(held.cost_price * held.units) - sum(lot.cost for lot in lots)
                if cost <= 0:
                    cost = round(held.cost_price * gap)
                    flags.append("estimate uses the broker's average cost")
                lots.insert(0, Lot(before.isoformat(), gap, cost, True))
            elif gap < -1e-9:
                flags.append("history shows more units than the holdings file")
        plans.append(FundPlan(sym, ts[0].name if ts else held.name, ts, lots, sum(lot.units for lot in lots),
                              sum(lot.cost for lot in lots), held.value if held else None, flags))
    return sorted(plans, key=lambda p: p.name)


def set_total(trades: list[Trade], total: float) -> list[Trade]:
    """The user's unit count: the newest buy takes the difference, then older ones."""
    out = [replace(t) for t in trades]
    buys = sorted((t for t in out if t.action == "buy"), key=lambda t: t.date, reverse=True)
    diff = total - sum(lot.units for lot in held_lots(trades))
    if diff > 0 and buys:
        # sells beyond the purchases would swallow the added units
        sold = sum(t.units for t in trades if t.action == "sell")
        buys[0].units += diff + max(0, sold - sum(t.units for t in buys))
    for t in buys:
        take = min(max(0, -diff), t.units)
        t.units -= take
        diff += take
    return out


def keep_stored_units(conn, broker: str, trades: list[Trade]) -> None:
    """A trade saved before keeps its units, so a re-import does not undo a correction."""
    used = set()
    for symbol in {t.symbol for t in trades}:
        ts = [t for t in trades if t.symbol == symbol and t.rate is not None]
        acc = match_account(conn, symbol, ts[0].name, broker) if ts else None
        for t in ts if acc else []:
            for row in conn.execute("SELECT id, units FROM trades WHERE account_id = ? AND date = ? AND action = ? "
                                    "AND amount = ? AND source = ? ORDER BY id",
                                    (acc["id"], t.date, t.action, round(t.amount * t.rate), broker)):
                if row["id"] not in used:
                    used.add(row["id"])
                    t.units, t.uncertain = row["units"], False
                    break


def typeable(trades: list[Trade]) -> bool:
    """Can a typed unit count make this fund saveable? Without a price only buys can be split."""
    if any(t.rate is None for t in trades) or len({t.currency for t in trades}) > 1:
        return False
    return all(t.units is not None for t in trades) or (
        all(t.action == "buy" for t in trades) and sum(t.amount for t in trades) > 0)


def split_units(f: FundPlan, total: float) -> FundPlan:
    """No price was found for some buys: share what the typed count adds to the known units
    between them by what each one cost. A count no higher than the known units is split anew."""
    known = sum(t.units for t in f.trades if t.units is not None)
    rest, fill = total - known, [t.units is None for t in f.trades]
    if rest <= 0:
        rest, fill = total, [True] * len(f.trades)
    paid = sum(t.amount for t, new in zip(f.trades, fill) if new)
    trades = [replace(t, units=rest * t.amount / paid if paid else 0) if new else replace(t) for t, new in zip(f.trades, fill)]
    lots = held_lots(trades)
    return replace(f, trades=trades, lots=lots, units=sum(lot.units for lot in lots), cost=sum(lot.cost for lot in lots))


def latest_value(symbol: str, units: float, on: str) -> int | None:
    """Shekel agorot of `units` at the latest price; None when there is no price or rate."""
    source = "maya" if symbol.isdigit() else "yahoo"
    try:
        currency, rows = getattr(sources, sources.PRICE_FETCHERS[source])(symbol)
        currency, price = estimates.in_major_units(currency, rows[-1][1])
        rate = 1 if currency == "ILS" else sources.fetch_fx_on(currency, on)
    except (sources.SourceError, ValueError, IndexError):
        return None
    return round(units * price * rate * 100)


def match_account(conn, symbol: str, name: str, broker: str):
    """First active account with this TASE number (exchange suffix ignored), else the same name.
    A Psagot fund only matches an account at Psagot or with no institution."""
    where = "active = 1"
    if broker == "psagot":
        where += " AND lower(trim(institution)) IN ('', 'psagot')"
    base = symbol.strip().upper().split(".")[0]
    for row in conn.execute(f"SELECT * FROM accounts WHERE {where} AND symbol != '' ORDER BY id"):
        if base and row["symbol"].upper().split(".")[0] == base:
            return row
    return conn.execute(f"SELECT * FROM accounts WHERE {where} AND name = ? ORDER BY id LIMIT 1", (name,)).fetchone()


def _balance(conn, account_id: int, on: str, balance: int) -> None:
    """One entered snapshot, unless the account already has that balance on that day."""
    if not conn.execute("SELECT 1 FROM snapshots WHERE account_id = ? AND date = ? AND balance = ? AND kind = 'entered' "
                        "AND holding_id IS NULL", (account_id, on, balance)).fetchone():
        conn.execute("INSERT INTO snapshots (id, account_id, date, balance, kind, created_at) VALUES (new_id(), ?, ?, ?, 'entered', ?)",
                     (account_id, on, balance, now()))


def save_import(conn, user: str, broker: str, funds: list[FundPlan], choices: dict, on: str,
                cash: int | None = None, cash_bucket: str = "emergency", owner: str = "joint") -> dict:
    """Save the ticked funds (those in `choices`) with their trades, units, cost and one balance."""
    label = BROKERS[broker]["name"]
    done = {"funds": 0, "trades": 0, "created": 0}
    priced = "units" not in BROKERS[broker]["transactions"]  # no holdings file: the balance comes from the price
    to_price = []
    with transaction(conn):
        for f in funds:
            pick = choices.get(f.symbol)
            if not pick:
                continue
            total = pick.get("units")
            if total and any(t.units is None for t in f.trades) and typeable(f.trades):
                f = split_units(f, total)
            if not saveable(f.trades):
                continue
            if total is not None and abs(total - f.units) > 1e-9:
                fixed = set_total(f.trades, total)
                lots = held_lots(fixed)
                f = replace(f, trades=fixed, lots=lots, units=total if lots else 0, cost=sum(lot.cost for lot in lots))
            currency = f.trades[0].currency if f.trades else "ILS"
            foreign = currency != "ILS"
            # the database holds shekels; a foreign fund also keeps what it cost in its own currency
            lots = shekel_lots(f.trades) if foreign else f.lots
            cost = sum(lot.cost for lot in lots) if foreign else f.cost
            trades = [replace(t, amount=round(t.amount * t.rate), fee=round(t.fee * t.rate)) for t in f.trades]
            acc = match_account(conn, f.symbol, f.name, broker)
            if acc is None and not f.lots:
                continue  # fully sold and never entered here
            source = "maya" if f.symbol.isdigit() else "yahoo"
            if acc is None:
                ira = pick["bucket"] == "ira"
                conn.execute(
                    "INSERT INTO accounts (id, name, bucket, portfolio, owner, institution, price_source, symbol, "
                    "currency, tax_method, exposure_currency) VALUES (new_id(), ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (f.name, "long_term" if ira else pick["bucket"], "ira" if ira else "", pick["owner"], label,
                     source, f.symbol, currency,
                     "foreign_fx" if foreign else "", currency if currency in ("USD", "EUR", "GBP") else ""))
                acc = conn.execute("SELECT * FROM accounts WHERE id = last_insert_rowid()").fetchone()
                done["created"] += 1
            elif prices_on() and not acc["symbol"]:  # matched by name: without these its value never follows a price
                conn.execute("UPDATE accounts SET price_source = ?, symbol = ? WHERE id = ?", (source, f.symbol, acc["id"]))
                if foreign:
                    conn.execute("UPDATE accounts SET currency = ?, tax_method = 'foreign_fx' WHERE id = ?", (currency, acc["id"]))
                acc = conn.execute("SELECT * FROM accounts WHERE id = ?", (acc["id"],)).fetchone()
            done["funds"] += 1
            # identical trades on one day are kept by count: add only what is not stored yet.
            # Estimated units (no units column) are not part of the identity; they are updated.
            rows = [(t.date, t.action, t.units, t.amount, t.fee, 0) for t in trades]
            rows += [(lot.date, "buy", lot.units, lot.cost, 0, 1) for lot in f.lots if lot.estimated]
            for lot in f.lots:  # a re-import with another date range replaces the estimated lot
                if lot.estimated:
                    conn.execute("DELETE FROM trades WHERE account_id = ? AND estimated = 1 AND NOT "
                                 "(date = ? AND units = ? AND amount = ?)", (acc["id"], lot.date, lot.units, lot.cost))
            seen = {}
            for r in rows:
                key = (r[0], r[1], r[3]) if priced else r[:4]
                seen[key] = seen.get(key, 0) + 1
                have = conn.execute("SELECT id, units, source FROM trades WHERE account_id = ? AND date = ? "
                                    "AND action = ? AND amount = ? ORDER BY id", (acc["id"], r[0], r[1], r[3])).fetchall()
                if priced:  # another broker's identical trade is not this one
                    have = [h for h in have if h["source"] == broker]
                else:
                    have = [h for h in have if h["units"] == r[2]]
                if len(have) < seen[key]:
                    conn.execute("INSERT INTO trades (id, account_id, date, action, units, amount, fee, estimated, source, "
                                 "created_at) VALUES (new_id(), ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                                 (acc["id"], *r, broker, now()))
                    done["trades"] += 1
                elif priced:
                    conn.execute("UPDATE trades SET units = ? WHERE id = ?", (r[2], have[seen[key] - 1]["id"]))
            if not f.lots:  # sold out
                conn.execute("UPDATE accounts SET shares = 0, invested = 0, tracked_units = 0, tracked_basis = 0 "
                             "WHERE id = ?", (acc["id"],))
                if foreign:
                    conn.execute("UPDATE accounts SET invested_fx = NULL, tracked_fx = NULL WHERE id = ?", (acc["id"],))
            else:
                since = date.fromordinal(round(sum(date.fromisoformat(lot.date).toordinal() * lot.units
                                                   for lot in lots) / f.units)).isoformat()
                conn.execute("UPDATE accounts SET shares = ?, invested = ?, invested_date = ?, tracked_since = ?, "
                             "tracked_units = ?, tracked_basis = ? WHERE id = ?",
                             (f.units, cost, since, since, f.units, cost, acc["id"]))
                if foreign and acc["currency"] == currency:
                    conn.execute("UPDATE accounts SET invested_fx = ?, tracked_fx = ? WHERE id = ?",
                                 (f.cost, cost / f.cost, acc["id"]))
            if f.value is not None:
                _balance(conn, acc["id"], on, f.value)
            elif not prices_on():  # nothing will price it: sold funds are 0, the rest are typed by hand
                last = logic.latest_balances(conn).get(acc["id"])
                if not f.lots:
                    if not last or last["balance"]:
                        logic.record_balance(conn, acc["id"], 0, on_date=on)
                elif not last:
                    done["unpriced"] = done.get("unpriced", 0) + 1
                elif acc["invested"] is not None and cost != acc["invested"]:
                    # move by what was bought or sold, so the gain in shekels stays; `acc` still has the old cost.
                    # Not _balance: going back to an amount saved earlier today must still be written.
                    logic.record_balance(conn, acc["id"], max(0, last["balance"] + cost - acc["invested"]), on_date=on)
                    done["moved"] = done.get("moved", 0) + 1
            elif priced:
                to_price.append((acc["id"], f.symbol, f.units if f.lots else 0))
            if not prices_on():
                conn.execute("UPDATE accounts SET price_source = '', shares = NULL WHERE id = ?", (acc["id"],))
            elif local_mode():  # added before the phone had prices: it needs a source for its new units
                conn.execute("UPDATE accounts SET price_source = ? WHERE id = ? AND price_source = ''",
                             (source, acc["id"]))
        if cash is not None:  # one cash account per broker, found again on the next import
            acc = conn.execute("SELECT id FROM accounts WHERE active = 1 AND name = ? ORDER BY id LIMIT 1",
                               (f"{label} cash",)).fetchone()
            if acc is None:
                ira = cash_bucket == "ira"
                conn.execute("INSERT INTO accounts (id, name, bucket, portfolio, owner, institution, exposure_market, "
                             "exposure_currency) VALUES (new_id(), ?, ?, ?, ?, ?, 'cash', 'ILS')",
                             (f"{label} cash", "long_term" if ira else cash_bucket, "ira" if ira else "", owner, label))
                acc = conn.execute("SELECT id FROM accounts WHERE id = last_insert_rowid()").fetchone()
            _balance(conn, acc["id"], on, cash)
        audit(conn, user, "broker_imported", {"broker": broker, "funds": done["funds"], "trades": done["trades"]})
    # looked up outside the transaction, so no network wait holds the database
    values = [(acc_id, latest_value(symbol, units, on) if units else 0) for acc_id, symbol, units in to_price]
    with transaction(conn):
        for acc_id, value in values:
            if value is None:
                done["unpriced"] = done.get("unpriced", 0) + 1
            else:
                _balance(conn, acc_id, on, value)
    return done


MAX_FILE = 5 * 1024 * 1024
BUCKET_CHOICES = ("long_term", "short_term", "emergency", "ira")


def add_routes(app, conn, current_user, render) -> None:
    def key(user) -> str:
        return f"broker_import:{user['name']}"

    def back(error: str) -> RedirectResponse:
        return RedirectResponse(f"/accounts/import?{urlencode({'_err': error})}", status_code=303)

    def draft_of(user):
        raw = get_setting(conn, key(user))
        d = json.loads(raw) if raw else None
        if d and datetime.fromisoformat(d["saved_at"]) > datetime.now() - timedelta(days=1):
            return d
        return None

    async def unlocked(request: Request, budget, fn, trades) -> None:
        """A network lookup off the event loop, letting other requests in while it waits.
        It must not touch the database."""
        def run():
            with sources.limited(budget):
                fn(trades)

        lock = request.app.state.lock
        lock.release()
        try:
            await run_in_threadpool(run)
        finally:
            await lock.acquire()

    def drop(user) -> None:
        with transaction(conn):
            conn.execute("DELETE FROM settings WHERE key = ?", (key(user),))

    async def read_file(form, field: str):
        f = form.get(field)
        if f is None or not hasattr(f, "read"):
            return None
        data = await f.read(MAX_FILE + 1)
        if len(data) > MAX_FILE:
            raise BrokerFileError("The file is larger than 5 MB.")
        return read_xlsx(data) if data else None

    @app.get("/accounts/import", response_class=HTMLResponse)
    def import_page(request: Request, user=Depends(current_user)):
        return render(request, "import.html", user, brokers=BROKERS, error=request.query_params.get("_err", "")[:300])

    @app.post("/accounts/import")
    async def import_upload(request: Request, user=Depends(current_user)):
        if int(request.headers.get("content-length") or 0) > 2 * MAX_FILE + 1024 * 1024:
            return back("The file is larger than 5 MB.")
        form = await request.form()
        broker = str(form.get("broker", ""))
        if broker not in BROKERS:
            return back("Choose a broker.")
        try:
            tx = await read_file(form, "transactions")
            if tx is None:
                return back("Attach the transactions file.")
            hold = await read_file(form, "holdings")
            trades, skipped, first, cash = parse_transactions(tx, broker)
            budget = sources.Budget()
            await unlocked(request, budget, add_rates, trades)
            if "units" not in BROKERS[broker]["transactions"]:
                keep_stored_units(conn, broker, trades)
            await unlocked(request, budget, estimate_units, trades)
            plans = combine(trades, parse_holdings(hold, broker) if hold else None, first)
        except BrokerFileError as exc:
            return back(str(exc))
        except ValueError:
            return back("This Excel file could not be read.")
        if not plans:
            return back("No purchases or holdings were found in the files.")
        draft = {"broker": broker, "on": date.today().isoformat(), "saved_at": datetime.now().isoformat(),
                 "skipped": skipped, "cash": cash, "has_holdings": hold is not None, "funds": [asdict(p) for p in plans]}
        with transaction(conn):
            set_setting(conn, key(user), json.dumps(draft, ensure_ascii=False))
        return RedirectResponse("/accounts/import/preview", status_code=303)

    @app.get("/accounts/import/preview", response_class=HTMLResponse)
    def import_preview(request: Request, user=Depends(current_user)):
        d = draft_of(user)
        if d is None:
            return RedirectResponse("/accounts/import", status_code=303)
        funds = []
        for f in d["funds"]:
            acc = match_account(conn, f["symbol"], f["name"], d["broker"])
            trades = [Trade(**t) for t in f["trades"]]
            currency = trades[0].currency if trades else "ILS"
            cost_ils = f["cost"]
            if currency != "ILS":
                cost_ils = sum(lot.cost for lot in shekel_lots(trades)) if saveable(trades) else None
            units = None
            if all(t.units is not None for t in trades):
                units = logic.plain_number(f["units"]).removesuffix(".0")
            funds.append({**f, "acc": acc, "currency": currency, "cost_ils": cost_ils, "typeable": typeable(trades),
                          "typed": units, "unpriced": units is None,
                          "no_rate": any(t.rate is None for t in trades)})
        owners = ["joint", *[r["name"] for r in conn.execute("SELECT name FROM users ORDER BY id")]]
        return render(request, "import_preview.html", user, d=d, funds=funds, owners=owners,
                      error=request.query_params.get("_err", "")[:300],
                      broker=BROKERS[d["broker"]]["name"], no_units="units" not in BROKERS[d["broker"]]["transactions"])

    @app.post("/accounts/import/confirm")
    async def import_confirm(request: Request, user=Depends(current_user)):
        # Saving looks things up on other sites, so everything after the form runs off the event loop.
        return await run_in_threadpool(confirm, await request.form(), user)

    def confirm(form, user):
        d = draft_of(user)
        if d is None:
            return RedirectResponse("/accounts/import", status_code=303)
        owners = {"joint", *[r["name"] for r in conn.execute("SELECT name FROM users")]}
        owner = str(form.get("owner", "joint"))
        owner = owner if owner in owners else "joint"
        plans, choices = [], {}
        for f in d["funds"]:
            plans.append(FundPlan(**{**f, "trades": [Trade(**t) for t in f["trades"]],
                                     "lots": [Lot(**lot) for lot in f["lots"]]}))
            if form.get(f"take_{f['symbol']}"):
                bucket = str(form.get(f"bucket_{f['symbol']}", ""))
                choices[f["symbol"]] = {"bucket": bucket if bucket in BUCKET_CHOICES else "long_term", "owner": owner}
                typed = form.get(f"units_{f['symbol']}")
                unpriced = any(t["units"] is None for t in f["trades"])
                if typed is not None and "units" not in BROKERS[d["broker"]]["transactions"] and (typed or not unpriced):
                    try:
                        choices[f["symbol"]]["units"] = logic.parse_number(str(typed), logic.MAX_UNITS)
                    except ValueError:
                        query = urlencode({"_err": "Type the units as a number, 0 or more."})
                        return RedirectResponse(f"/accounts/import/preview?{query}", status_code=303)
        cash = None
        if form.get("cash_take"):
            try:
                cash = logic.parse_money(str(form.get("cash_amount", "")))
            except ValueError:
                return RedirectResponse(f"/accounts/import/preview?{urlencode({'_err': 'Type the free cash as an amount in shekels.'})}",
                                        status_code=303)
        cash_bucket = str(form.get("cash_bucket", ""))
        # Asked first: the import makes the app not empty. Someone who skipped setup stays out of it.
        in_setup = setup.is_fresh(conn) or setup.load(conn) is not None
        done = save_import(conn, user["name"], d["broker"], plans, choices, date.today().isoformat(), cash=cash,
                           cash_bucket=cash_bucket if cash_bucket in BUCKET_CHOICES else "emergency", owner=owner)
        drop(user)
        note = "".join(f"&{k}={done[k]}" for k in ("unpriced", "moved") if done.get(k))
        if in_setup:  # imported from inside first-time setup: carry on there
            setup.start(conn)
            return RedirectResponse(f"/setup?step=funds{note}", status_code=303)
        return RedirectResponse(f"/accounts?imported={done['funds']}{note}", status_code=303)

    @app.post("/accounts/import/cancel")
    def import_cancel(user=Depends(current_user)):
        drop(user)
        return RedirectResponse("/accounts/import", status_code=303)
