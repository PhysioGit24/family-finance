"""Business rules: balances, bucket summaries, the monthly session and the decision log."""
import hashlib
import json
import math
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

from . import calculator
from .db import BUCKETS, audit, get_setting, now, transaction

DEFAULT_DESTINATION = "long_term"


class LockedError(Exception):
    pass


# Commas only between thousands: "12,50" or "2.500,00" would otherwise be read as another amount.
GROUPED = r"(?:\d{1,3}(?:,\d{3})+|\d+)"
MAX_AMOUNT = 10**13  # agorot (100 billion shekels); far below what SQLite can store
MAX_UNITS = 10**9


# A pasted amount can carry ₪ and the invisible marks fmt_money puts around it.
PASTED = {ord("₪"): None, 0x2066: None, 0x2069: None}


def parse_number(text: str | None, limit: float = math.inf) -> float:
    """'1,234.56' -> 1234.56. ValueError for anything else, below zero or above `limit`."""
    text = (text or "").translate(PASTED).strip()
    if text.startswith("-"):
        raise ValueError("amounts cannot be negative")
    if not re.fullmatch(rf"(?:{GROUPED}(?:\.\d*)?|\.\d+)", text, re.ASCII):
        raise ValueError("Type a number such as 1,250 or 12.50.")
    if float(text.replace(",", "")) > limit:
        raise ValueError("That number is too large.")
    return float(text.replace(",", ""))


def plain_number(value: float) -> str:
    """Every digit of a number and no exponent, so parse_number gives back exactly the same."""
    return f"{Decimal(repr(value)):f}"


def parse_money(text: str | None) -> int:
    """'12,345.6' -> 1234560 agorot. Blank means zero."""
    text = (text or "").translate(PASTED).strip()
    if not text:
        return 0
    # "1.500" is more likely fifteen hundred written the European way than one and a half.
    if re.fullmatch(r"\d{1,3}\.\d{3}", text, re.ASCII):
        raise ValueError("Type an amount such as 1,250 or 12.50.")
    return round(parse_number(text, MAX_AMOUNT / 100) * 100)


# Wrapped around amounts and signed percentages: in a right-to-left sentence "+₪500" would
# otherwise show its plus sign on the wrong side. Invisible, and harmless in English.
LTR, END = "\u2066", "\u2069"


def fmt_money(agorot: int | None, sign: bool = False) -> str:
    """'₪1,250', '−₪1,250', or with sign=True '+₪1,250' for a change."""
    if agorot is None:
        return "—"
    mark = "−" if round(agorot / 100) < 0 else ("+" if sign else "")
    return f"{LTR}{mark}₪{abs(agorot) / 100:,.0f}{END}"


def fmt_pct(value: float | None, digits: int = 1) -> str:
    """A change in percent: '+2.5%' or '−1.0%'."""
    if value is None:
        return "—"
    text = f"{value:+.{digits}f}%".replace("-", "−")
    return f"{LTR}{text}{END}"


def fmt_units(units: float | None, grouped: bool = True) -> str:
    """1250.0625 -> '1,250.0625'. Every digit kept, since forms post back what they show."""
    if units is None:
        return ""
    return f"{units:{',' if grouped else ''}.6f}".rstrip("0").rstrip(".")


def fmt_money_input(agorot: int | None) -> str:
    """An amount for a form field: '1250' or '1250.35', so saving a form never rounds it."""
    if not agorot:
        return ""
    return f"{agorot // 100}" if agorot % 100 == 0 else f"{agorot / 100:.2f}"


def fmt_unit_price(agorot: int | None) -> str:
    return "—" if agorot is None else f"₪{agorot / 100:,.2f}"


def fmt_month_label(month: str, short: bool = False) -> str:
    """'2026-10' -> 'October 2026' ('October' with short=True). Anything else passes through."""
    try:
        d = datetime.strptime(month[:7], "%Y-%m")
    except (TypeError, ValueError):
        return month
    return d.strftime("%B") if short else d.strftime("%B %Y")


def fmt_date_label(value: str) -> str:
    """'2026-10-18' -> '18 Oct 2026'; a bare month goes through fmt_month_label."""
    try:
        d = datetime.strptime(value[:10], "%Y-%m-%d")
    except (TypeError, ValueError):
        return fmt_month_label(value)
    return f"{d.day} {d.strftime('%b %Y')}"


def fmt_months(n: int | None) -> str:
    if n is None:
        return "—"
    if n < 24:
        return f"{n} month{'s' if n != 1 else ''}"
    years, months = divmod(n, 12)
    out = f"{years} year{'s' if years != 1 else ''}"
    return out + (f", {months} month{'s' if months != 1 else ''}" if months else "")


def parse_date(text: str | None, latest: date | None = None) -> str | None:
    """A date from a form as YYYY-MM-DD, None when blank. ValueError for one that doesn't
    exist or is far off: a browser's date box takes a five-digit year without complaint."""
    text = (text or "").strip()
    if not text:
        return None
    day = datetime.strptime(text, "%Y-%m-%d").date()
    if not date(1950, 1, 1) <= day <= (latest or date(date.today().year + 100, 12, 31)):
        raise ValueError("that date is out of range")
    return day.isoformat()


def current_month(today: date | None = None) -> str:
    today = today or date.today()
    return f"{today.year:04d}-{today.month:02d}"


def latest_holding_balances(conn: sqlite3.Connection) -> dict[int, sqlite3.Row]:
    """Latest balance entered per active holding, keyed by holding id (estimates excluded)."""
    rows = conn.execute(
        """
        SELECT s.* FROM snapshots s
        JOIN (SELECT holding_id, MAX(id) AS id FROM snapshots
              WHERE kind = 'entered' AND holding_id IS NOT NULL GROUP BY holding_id) last
          ON last.id = s.id
        JOIN holdings h ON h.id = s.holding_id AND h.active = 1
        """
    ).fetchall()
    return {r["holding_id"]: r for r in rows}


def latest_balances(conn: sqlite3.Connection) -> dict[int, dict]:
    """Latest tracked balance per active account, keyed by account id (estimates
    excluded). An account with active holdings is the sum of its holdings' own
    latest entered balances; an account with none is its own latest entry."""
    rows = conn.execute(
        """
        SELECT s.* FROM snapshots s
        JOIN (SELECT account_id, MAX(id) AS id FROM snapshots
              WHERE kind = 'entered' AND holding_id IS NULL GROUP BY account_id) last
          ON last.id = s.id
        JOIN accounts a ON a.id = s.account_id AND a.active = 1
        """
    ).fetchall()
    out: dict[int, dict] = {r["account_id"]: dict(r) for r in rows}

    holding_latest = latest_holding_balances(conn)
    by_account: dict[int, list[int]] = {}
    for h in conn.execute("SELECT id, account_id FROM holdings WHERE active = 1"):
        by_account.setdefault(h["account_id"], []).append(h["id"])
    for acc_id, hold_ids in by_account.items():
        snaps = [holding_latest[hid] for hid in hold_ids if hid in holding_latest]
        if snaps:
            out[acc_id] = {"balance": sum(s["balance"] for s in snaps), "date": max(s["date"] for s in snaps)}
        else:  # an old overall balance stops counting once the account is split, as in estimates.current_values
            out.pop(acc_id, None)
    return out


def latest_entered(conn, account_id: int, nonzero: bool = False) -> int:
    """The last balance recorded for one account itself, removed or not; 0 when there's none."""
    row = conn.execute(
        "SELECT balance FROM snapshots WHERE account_id = ? AND kind = 'entered' AND holding_id IS NULL "
        + ("AND balance != 0 " if nonzero else "") + "ORDER BY id DESC LIMIT 1", (account_id,)).fetchone()
    return row["balance"] if row else 0


@dataclass
class BucketSummary:
    key: str
    label: str
    balance: int = 0
    target: int = 0
    last_updated: str | None = None
    accounts: list = field(default_factory=list)

    @property
    def percent(self) -> int | None:
        if not self.target:
            return None
        return min(999, round(self.balance * 100 / self.target))


def bucket_summaries(conn: sqlite3.Connection) -> list[BucketSummary]:
    balances = latest_balances(conn)
    summaries = {k: BucketSummary(k, label) for k, label in BUCKETS.items()}
    for acc in conn.execute("SELECT * FROM accounts WHERE active = 1 ORDER BY bucket, name"):
        s = summaries[acc["bucket"]]
        snap = balances.get(acc["id"])
        s.accounts.append((acc, snap))
        if snap:
            s.balance += snap["balance"]
            if not s.last_updated or snap["date"] > s.last_updated:
                s.last_updated = snap["date"]
    for g in conn.execute("SELECT bucket, SUM(target_amount) t FROM goals WHERE active = 1 GROUP BY bucket"):
        summaries[g["bucket"]].target = g["t"] or 0
    emergency = summaries["emergency"]
    status = emergency_status(conn, emergency.balance)
    if status["target_max"]:
        emergency.target = status["target_max"]
    return list(summaries.values())


def emergency_status(conn: sqlite3.Connection, balance: int) -> dict:
    expenses = int(get_setting(conn, "monthly_expenses") or 0)
    lo = float(get_setting(conn, "emergency_months_min") or 3)
    hi = float(get_setting(conn, "emergency_months_max") or 4)
    months = balance / expenses if expenses else None
    if months is None:
        state = "unknown"
    elif months < lo:
        state = "below"
    elif months <= hi:
        state = "ok"
    else:
        state = "above"
    return {
        "monthly_expenses": expenses,
        "months": months,
        "min": lo,
        "max": hi,
        "state": state,
        "target_min": round(expenses * lo),
        "target_max": round(expenses * hi),
        "shortfall": max(0, round(expenses * lo) - balance) if expenses else 0,
    }


# ---- monthly session -------------------------------------------------------

def get_session(conn: sqlite3.Connection, month: str) -> sqlite3.Row | dict:
    """For showing a month: one nobody has saved anything in yet is an empty draft, not a new row."""
    row = conn.execute("SELECT * FROM sessions WHERE month = ?", (month,)).fetchone()
    return row or {"id": None, "month": month, "savings_amount": 0, "answers": "{}", "notes": "", "status": "draft",
                   "approved_at": None}


def get_or_create_session(conn: sqlite3.Connection, month: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM sessions WHERE month = ?", (month,)).fetchone()
    if row:
        return row
    with transaction(conn):
        conn.execute("INSERT INTO sessions (id, month, created_at) VALUES (new_id(), ?, ?)", (month, now()))
    return conn.execute("SELECT * FROM sessions WHERE month = ?", (month,)).fetchone()


def _require_draft(session: sqlite3.Row) -> None:
    if session["status"] == "approved":
        raise LockedError(f"{session['month']} is approved and locked")


def record_balance(conn, account_id: int, balance: int, holding_id: int | None = None,
                   session_id: int | None = None, on_date: str | None = None) -> None:
    """One entered balance. History is append-only, so this never overwrites. The caller holds the transaction."""
    conn.execute(
        "INSERT INTO snapshots (id, account_id, holding_id, date, balance, kind, session_id, created_at) "
        "VALUES (new_id(), ?, ?, ?, ?, 'entered', ?, ?)",
        (account_id, holding_id, on_date or date.today().isoformat(), balance, session_id, now()))


def save_balances(conn, session, balances: dict[int, int], user: str, on_date: str | None = None,
                  holdings: bool = False) -> None:
    """Record this session's entered balances, keyed by account id, or by holding id (a fund
    inside a multi-fund account) with `holdings`. Ones that didn't change are skipped."""
    _require_draft(session)
    column = "holding_id" if holdings else "account_id"
    already = {r["id"]: r["balance"] for r in conn.execute(
        f"""SELECT {column} id, balance FROM snapshots
            WHERE id IN (SELECT MAX(id) FROM snapshots
                         WHERE session_id = ? AND holding_id IS {'NOT ' if holdings else ''}NULL GROUP BY {column})""",
        (session["id"],))}
    accounts = {r["id"]: r["account_id"] for r in conn.execute("SELECT id, account_id FROM holdings")} if holdings else {}
    changed = {k: v for k, v in balances.items() if already.get(k) != v and (not holdings or k in accounts)}
    if not changed:
        return
    with transaction(conn):
        for key, balance in changed.items():
            record_balance(conn, accounts.get(key, key), balance, key if holdings else None, session["id"], on_date)
        # Only a month left open from the two-approval rule has any: don't credit it to the changed month.
        conn.execute("DELETE FROM approvals WHERE session_id = ?", (session["id"],))
        audit(conn, user, "balances_saved", {"month": session["month"], "holdings" if holdings else "accounts": len(changed)})


def suggested_allocation(conn, savings: int) -> tuple[dict[str, int], list[str]]:
    """Default: everything to long-term savings. Hints, never automatic moves."""
    alloc = {DEFAULT_DESTINATION: savings}
    hints = []
    emergency_balance = sum(
        s.balance for s in bucket_summaries(conn) if s.key == "emergency"
    )
    status = emergency_status(conn, emergency_balance)
    if status["state"] == "below" and status["shortfall"]:
        hints.append(
            f"The emergency fund covers {status['months']:.1f} months, below your "
            f"{status['min']:g}-month minimum. {fmt_money(status['shortfall'])} would bring it to "
            f"{status['min']:g} months."
        )
    elif status["state"] == "unknown":
        hints.append("Set your monthly living expenses in Settings to track emergency fund coverage.")
    return alloc, hints


def save_plan(conn, session, savings: int, allocation: dict[str, int], answers: dict, notes: str, user: str,
              withdrawal: tuple[str, int, str] | None = None, remove_withdrawals: set[str] = frozenset()) -> None:
    """`withdrawal` is (bucket, amount, note) and replaces that bucket's one for the month."""
    _require_draft(session)
    if withdrawal and (withdrawal[0] not in BUCKETS or withdrawal[1] <= 0):
        raise ValueError("to record money taken out, choose a bucket and an amount above zero")
    unknown = set(allocation) - set(BUCKETS)
    if unknown:
        raise ValueError(f"unknown bucket: {', '.join(sorted(unknown))}")
    if sum(allocation.values()) != savings:
        raise ValueError(
            f"the split adds up to {fmt_money(sum(allocation.values()))}, "
            f"but this month's savings are {fmt_money(savings)}"
        )
    row = conn.execute("SELECT savings_amount, notes FROM sessions WHERE id = ?", (session["id"],)).fetchone()
    before = (row["savings_amount"], row["notes"] or "", allocations(conn, session["id"]))
    taken = _withdrawal_set(conn, session["id"])
    with transaction(conn):
        conn.execute(
            "UPDATE sessions SET savings_amount = ?, answers = ?, notes = ? WHERE id = ?",
            (savings, json.dumps(answers, ensure_ascii=False), notes, session["id"]),
        )
        conn.execute("DELETE FROM allocations WHERE session_id = ?", (session["id"],))
        for bucket, amount in allocation.items():
            if amount:
                conn.execute(
                    "INSERT INTO allocations (session_id, bucket, amount) VALUES (?, ?, ?)",
                    (session["id"], bucket, amount),
                )
        for bucket in remove_withdrawals | ({withdrawal[0]} if withdrawal else set()):
            conn.execute("DELETE FROM withdrawals WHERE session_id = ? AND bucket = ?", (session["id"], bucket))
        if withdrawal:
            conn.execute("INSERT INTO withdrawals (id, session_id, bucket, amount, note, created_at) VALUES (new_id(), ?, ?, ?, ?, ?)",
                         (session["id"], *withdrawal, now()))
        # As in save_balances: an old approval doesn't carry over to a changed plan.
        if (savings, notes or "", {b: a for b, a in allocation.items() if a}) != before or _withdrawal_set(conn, session["id"]) != taken:
            conn.execute("DELETE FROM approvals WHERE session_id = ?", (session["id"],))
        audit(conn, user, "plan_saved", {"month": session["month"]})


def allocations(conn, session_id: int) -> dict[str, int]:
    rows = conn.execute("SELECT bucket, amount FROM allocations WHERE session_id = ?", (session_id,))
    return {r["bucket"]: r["amount"] for r in rows}


def withdrawals(conn, session_id: int) -> list:
    return conn.execute("SELECT bucket, amount, note FROM withdrawals WHERE session_id = ? ORDER BY id",
                        (session_id,)).fetchall()


def _withdrawal_set(conn, session_id: int) -> set[tuple]:
    return {tuple(r) for r in withdrawals(conn, session_id)}


def plan_saved(conn, session) -> bool:
    """A plan can be saved as ₪0, so the amount alone doesn't say whether one was."""
    return bool(session["savings_amount"]) or conn.execute(
        "SELECT 1 FROM audit_log WHERE action = 'plan_saved' AND json_extract(detail, '$.month') = ? LIMIT 1",
        (session["month"],)).fetchone() is not None


def plan_fingerprint(conn, session) -> str:
    """What the Approve button was looking at: the amount, the split and the withdrawals."""
    plan = [session["savings_amount"], sorted(allocations(conn, session["id"]).items()),
            sorted(_withdrawal_set(conn, session["id"]))]
    return hashlib.sha256(json.dumps(plan).encode()).hexdigest()


def calculator_results(conn, session) -> list[calculator.Result]:
    from . import portfolio  # portfolio builds on this module
    return portfolio.session_results(conn, session)


def approve(conn, session, user_id: int, user_name: str) -> None:
    """Record the approval and lock the month: either partner's is enough."""
    _require_draft(session)
    if not plan_saved(conn, session):
        raise ValueError("Save the plan before approving.")
    if session["savings_amount"] and not allocations(conn, session["id"]):
        raise ValueError("save the split before approving")
    with transaction(conn):
        conn.execute(
            "INSERT OR IGNORE INTO approvals (session_id, user_id, approved_at) VALUES (?, ?, ?)",
            (session["id"], user_id, now()),
        )
        audit(conn, user_name, "approved", {"month": session["month"]})
        # Build the to-do list of transfers, then lock. Each line names its fund when
        # there is one, so ticking it off can add the units and money to that fund.
        from . import portfolio  # portfolio builds on this module
        planned = {r.portfolio: r for r in calculator_results(conn, session) if r.plans}
        for bucket, amount in allocations(conn, session["id"]).items():
            if bucket in planned:
                continue
            verb = "Invest in" if bucket == "long_term" else "Move to"
            funds = conn.execute(
                "SELECT id FROM accounts WHERE active = 1 AND bucket = ? AND portfolio != 'ira' "
                "AND id NOT IN (SELECT account_id FROM holdings WHERE active = 1)", (bucket,)
            ).fetchall()
            unpriced = {f.real_id for f in portfolio.group_funds(conn, bucket) if f.unpriced and f.kind == "account"}  # maybe a typo
            funds = [f for f in funds if f["id"] not in unpriced]
            conn.execute(
                "INSERT INTO transfers (id, session_id, description, amount, account_id, action) VALUES (new_id(), ?, ?, ?, ?, 'move')",
                (session["id"], f"{verb} {BUCKETS[bucket]}", amount, funds[0]["id"] if len(funds) == 1 else None),
            )
        for result in planned.values():
            for line in result.lines:
                units = f"{line.units} units of " if line.units else ""
                verb = "Sell" if line.action == "sell" else "Buy"
                is_holding = line.account_id >= calculator.HOLDING_ID_OFFSET
                conn.execute(
                    "INSERT INTO transfers (id, session_id, description, amount, account_id, holding_id, units, action) "
                    "VALUES (new_id(), ?, ?, ?, ?, ?, ?, ?)",
                    (session["id"], f"{verb} {units}{line.fund_name}", line.amount,
                     None if is_holding else line.account_id,
                     line.account_id - calculator.HOLDING_ID_OFFSET if is_holding else None, line.units, line.action),
                )
            left = result.plans[0].cash_left
            if left >= 100:  # a shekel or more the plan couldn't place, or it would vanish from the totals
                conn.execute(
                    "INSERT INTO transfers (id, session_id, description, amount, action) VALUES (new_id(), ?, ?, ?, 'move')",
                    (session["id"], f"Left as cash from {calculator.PORTFOLIOS[result.portfolio]}", left))
        conn.execute(
            "UPDATE sessions SET status = 'approved', approved_at = ? WHERE id = ?",
            (now(), session["id"]),
        )
        audit(conn, user_name, "month_locked", {"month": session["month"]})


def approvers(conn, session_id: int) -> list[str]:
    rows = conn.execute(
        "SELECT u.name FROM approvals a JOIN users u ON u.id = a.user_id WHERE a.session_id = ? ORDER BY a.approved_at",
        (session_id,),
    )
    return [r["name"] for r in rows]


def _value_now(conn, account_id: int | None = None, holding_id: int | None = None) -> int:
    """What one fund is worth today, following its price since the balance was last entered.
    A purchase moves this value, not the old balance, or the growth in between would be lost."""
    from . import estimates  # builds on this module
    if holding_id:
        now_worth = estimates.holding_current_values(conn).get(holding_id)
    else:
        now_worth = estimates.current_values(conn).get(account_id)
    if now_worth:
        return now_worth[0]
    if not holding_id:
        return latest_entered(conn, account_id)
    row = conn.execute("SELECT balance FROM snapshots WHERE holding_id = ? AND kind = 'entered' ORDER BY id DESC LIMIT 1",
                       (holding_id,)).fetchone()
    return row["balance"] if row else 0


def apply_purchase(conn, account_id: int, units: float | None, amount: int, sell: bool = False) -> dict:
    """Add a purchase (or take away a sale) on one fund: its units, its balance and the
    money invested. Returns what changed, so `undo_purchase` can reverse it exactly.
    The caller holds the transaction."""
    from . import gains, portfolio  # both build on this module
    acc = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
    if not acc:
        return {}
    sign = -1 if sell else 1
    old_balance = _value_now(conn, account_id)
    applied = {"account_id": account_id, "shares": None, "invested": 0}
    balance = max(0, old_balance + sign * amount)
    price = portfolio.market_price(conn, acc)
    if units is None and price and acc["shares"] is not None:
        units = round(amount / price, 6)  # as many digits as the forms show; only the money is known, and this fund's value is its units
    if units and acc["shares"] is not None:
        shares = max(0.0, acc["shares"] + sign * units)
        conn.execute("UPDATE accounts SET shares = ? WHERE id = ?", (shares, account_id))
        applied["shares"] = shares - acc["shares"]
        applied["basis"] = gains.follow_units(conn, account_id, None if sell else amount)
        if price:
            balance = round(shares * price)
    if sell:
        # A sale takes its share of the money invested with it.
        invested = acc["invested"] or 0
        delta = -round(invested * min(1.0, amount / old_balance)) if old_balance else 0
    elif not acc["invested"] and old_balance:
        # Already held, at a cost nobody typed in: this purchase alone isn't the money
        # invested, and recording it as such would turn the rest into a huge false gain.
        delta = 0
    else:
        delta = amount
    if delta:
        conn.execute("UPDATE accounts SET invested = ? WHERE id = ?", ((acc["invested"] or 0) + delta, account_id))
        applied["invested"] = delta
    record_balance(conn, account_id, balance)
    applied["balance"] = balance - old_balance
    return applied


def apply_holding_purchase(conn, holding_id: int, amount: int, sell: bool = False) -> dict:
    """A fund inside a multi-fund account has no units of its own: its balance moves by the amount."""
    h = conn.execute("SELECT account_id FROM holdings WHERE id = ?", (holding_id,)).fetchone()
    if not h:
        return {}
    old = _value_now(conn, holding_id=holding_id)
    new = max(0, old + (-amount if sell else amount))
    record_balance(conn, h["account_id"], new, holding_id)
    return {"holding_id": holding_id, "account_id": h["account_id"], "balance": new - old}


def undo_purchase(conn, applied: dict) -> None:
    if applied.get("holding_id"):
        record_balance(conn, applied["account_id"],
                       max(0, _value_now(conn, holding_id=applied["holding_id"]) - applied["balance"]), applied["holding_id"])
        return
    acc = conn.execute("SELECT * FROM accounts WHERE id = ?", (applied.get("account_id"),)).fetchone()
    if not acc:
        return
    balance = max(0, _value_now(conn, acc["id"]) - applied.get("balance", 0))
    if applied.get("shares") and acc["shares"] is not None:
        from . import gains, portfolio
        shares = max(0.0, acc["shares"] - applied["shares"])
        conn.execute("UPDATE accounts SET shares = ? WHERE id = ?", (shares, acc["id"]))
        price = portfolio.market_price(conn, acc)
        if price:
            balance = round(shares * price)
        gains.follow_units(conn, acc["id"], -applied["basis"] if "basis" in applied else None, exact=True)
    if applied.get("invested"):
        conn.execute("UPDATE accounts SET invested = ? WHERE id = ?", (max(0, (acc["invested"] or 0) - applied["invested"]), acc["id"]))
    if applied.get("balance"):
        record_balance(conn, acc["id"], balance)


TRANSFER_WORDING = re.compile(r"^(Buy|Sell)\s+(?:([\d.]+)\s+units?\s+of\s+)?(.+)$", re.IGNORECASE)


def isolate(text: str, name: str) -> str:
    """`text` with a Hebrew `name` isolated, so the two directions don't mix in an English sentence."""
    return text.replace(name, f"\u2068{name}\u2069") if re.search("[\u0590-\u05ff]", name) else text


def isolate_transfer(description: str) -> str:
    m = TRANSFER_WORDING.match(description or "")
    return isolate(description, m.group(3)) if m else description


def transfer_fund(conn, t) -> dict:
    """Which fund a checklist line is about: {account_id, holding_id, units, action}. Lines
    made before transfers named their fund (or by an older version) only have the wording,
    "Buy 4 units of X", so the fund is found by that name: a plain fund first, then a
    fund inside a multi-fund account."""
    keys = t.keys()
    out = {"account_id": t["account_id"], "holding_id": t["holding_id"] if "holding_id" in keys else None,
           "units": t["units"], "action": t["action"]}
    if out["account_id"] or out["holding_id"]:
        return out
    m = TRANSFER_WORDING.match(t["description"] or "")
    if not m:
        return out
    name = m.group(3).strip()
    out["action"] = m.group(1).lower()
    if out["units"] is None and m.group(2):
        out["units"] = float(m.group(2))
    row = conn.execute("SELECT id FROM accounts WHERE active = 1 AND name = ? COLLATE NOCASE ORDER BY id LIMIT 1",
                       (name,)).fetchone()
    if row:
        out["account_id"] = row["id"]
        return out
    row = conn.execute("SELECT id FROM holdings WHERE active = 1 AND name = ? COLLATE NOCASE ORDER BY id LIMIT 1",
                       (name,)).fetchone()
    if row:
        out["holding_id"] = row["id"]
    return out


def mark_transfer(conn, transfer_id: int, done: bool, user: str,
                  units: float | None = None, amount: int | None = None, fund_id: int | None = None) -> None:
    """Tick a transfer off (or back on). A transfer with a fund adds what was actually
    bought (units and amount, defaulting to the plan) to that fund; un-ticking reverses it."""
    t = conn.execute("SELECT * FROM transfers WHERE id = ?", (transfer_id,)).fetchone()
    if not t or bool(t["done"]) == done:
        return
    fund = transfer_fund(conn, t)
    # Compared here, not in SQL: a number too big for SQLite would be a crash of its own.
    if fund_id and fund_id not in {r["id"] for r in conn.execute("SELECT id FROM accounts")}:
        raise ValueError("That fund doesn't exist")
    if fund_id:  # picked on the checklist for a line that names no fund
        fund.update(account_id=fund_id, holding_id=None)
    sell = fund["action"] == "sell"
    with transaction(conn):
        applied, set_fund, values = None, "", ()
        if done and (fund["account_id"] or fund["holding_id"]):
            planned = fund["units"]
            units = planned if units is None else units
            if amount is None or (amount == t["amount"] and planned and units != planned):
                # Only the units were changed: the money follows them at the planned price.
                amount = round(t["amount"] * units / planned) if planned and units is not None else t["amount"]
            if fund["account_id"]:
                applied = apply_purchase(conn, fund["account_id"], units, amount, sell=sell)
            else:
                applied = apply_holding_purchase(conn, fund["holding_id"], amount, sell=sell)
            set_fund = ", amount = ?, units = ?, account_id = ?, holding_id = ?, action = ?"
            values = (amount, units, fund["account_id"], fund["holding_id"], fund["action"])
            applied = json.dumps(applied)
        elif not done and t["applied"]:
            undo_purchase(conn, json.loads(t["applied"]))
        conn.execute(  # one statement: the database lets an approved month's transfer change only while ticking it
            f"UPDATE transfers SET done = ?, done_at = ?, applied = ?{set_fund} WHERE id = ?",
            (1 if done else 0, now() if done else None, applied, *values, transfer_id),
        )
        audit(conn, user, "transfer_done" if done else "transfer_undone", {"id": transfer_id})


def decision_log(conn) -> list[dict]:
    out = []
    for s in conn.execute("SELECT * FROM sessions WHERE status = 'approved' ORDER BY month DESC"):
        out.append(
            {
                "session": s,
                "answers": json.loads(s["answers"] or "{}"),
                "allocations": allocations(conn, s["id"]),
                "withdrawals": withdrawals(conn, s["id"]),
                "approvers": approvers(conn, s["id"]),
                "transfers": conn.execute(
                    "SELECT * FROM transfers WHERE session_id = ? ORDER BY id", (s["id"],)
                ).fetchall(),
            }
        )
    return out
