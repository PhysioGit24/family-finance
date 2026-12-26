"""First-time setup: goals, comfort with drops, a long-term split, accounts and funds.

Answers stay in a draft (one JSON setting) until "Finish setup", because balances and
history can't be deleted once saved. Every step can be skipped. The wizard is only open
while the app is empty, or while a draft is unfinished; only an empty app is sent to it.

The split is the household's own target for stocks, bonds and cash. On finishing, each
fund's target starts as its type's share divided between the funds of that type, within
each of long-term savings and the IRA. Nothing here suggests a split.
"""
import json
import re
from datetime import date
from urllib.parse import urlencode

from fastapi import Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse

from . import estimates, jobs, logic, lookup, track_list
from .db import audit, get_setting, set_setting, transaction
from .sources import PRICE_FETCHERS

STEPS = {"goals": "Goals", "comfort": "Ups and downs", "split": "Your split", "accounts": "Accounts", "funds": "Funds"}
ORDER = [*STEPS, "review"]
GOALS = {  # bucket -> (heading, hint, {key: name})
    "short_term": ("Short term", "Things you plan to pay for in the next few years.",
                   {"car": "Car", "vacation": "Vacation", "wedding": "Wedding", "home": "Home down payment",
                    "short_other": "Something else"}),
    "long_term": ("Long term", "Money you can leave alone for many years.",
                  {"retirement": "Retirement", "education": "Children's education",
                   "independence": "Financial independence", "long_other": "Something else"}),
}
DROPS = {5: 95_000, 15: 85_000, 25: 75_000, 40: 60_000}  # % -> what 100,000 becomes
PARTS = {"stocks": "Stocks", "bonds": "Bonds", "cash": "Cash"}
BAD_YEAR = {"stocks": 40, "bonds": 10, "cash": 0}  # an example, shown as one: % each type falls
ACCOUNTS = {
    "bank": ("Bank savings", "Deposits and savings accounts"),
    "broker": ("Investment account", "At a bank or a broker. You add its funds in the next step."),
    "ira": ("Self-managed IRA", "You choose the funds yourself. You add them in the next step."),
    "hishtalmut": ("Keren Hishtalmut", "Study fund, usually through work"),
    "pension": ("Pension", "Your pension fund"),
}
WITH_BALANCE = ("bank", "hishtalmut", "pension")
WITH_TRACK = ("hishtalmut", "pension")
PLACES = {"long_term": "Investment account", "ira": "IRA"}
MAX_FUNDS = 60
UNDERSTOOD = "Tick “I understand” to continue."


def load(conn) -> dict | None:
    raw = get_setting(conn, "setup_draft")
    return json.loads(raw) if raw else None


def _save(conn, draft: dict) -> None:
    with transaction(conn):
        set_setting(conn, "setup_draft", json.dumps(draft, ensure_ascii=False))


def start(conn) -> None:
    """Keep setup open once something is saved, even if no step was saved yet."""
    if load(conn) is None:
        _save(conn, {})


def is_empty(conn) -> bool:
    return not conn.execute("SELECT 1 FROM accounts UNION ALL SELECT 1 FROM goals LIMIT 1").fetchone()


def is_fresh(conn) -> bool:
    """Nothing entered yet, and setup neither finished nor skipped."""
    return not get_setting(conn, "setup_done") and is_empty(conn)


def is_open(conn) -> bool:
    """While nothing is entered (so a skip can be undone), or while a draft is unfinished."""
    return is_empty(conn) or load(conn) is not None


def imported(conn) -> list:
    """Funds a broker file already saved as accounts: setup shows them and never adds them again."""
    return conn.execute("SELECT name, symbol, shares, bucket, portfolio FROM accounts WHERE active = 1 "
                        "AND id IN (SELECT account_id FROM trades) ORDER BY name").fetchall()


def held_in(account) -> str:
    """An imported account's place in setup's terms: the IRA, or else the investment account."""
    return "ira" if (account["portfolio"] or account["bucket"]) == "ira" else "long_term"


def _money(text: str, what: str) -> int | None:
    if not text.strip():
        return None
    try:
        return logic.parse_money(text)
    except ValueError:
        raise ValueError(f"{what}: please type an amount in shekels.")


def read_goals(form, today: date | None = None) -> dict:
    this_year = (today or date.today()).year
    goals = []
    for bucket, (_, _, options) in GOALS.items():
        for key, label in options.items():
            if not form.get(f"goal_{key}"):
                continue
            name = str(form.get(f"name_{key}", "")).strip()[:80] or label
            year = str(form.get(f"year_{key}", "")).strip()
            if year and not (year.isascii() and year.isdigit() and this_year <= int(year) <= this_year + 80):
                raise ValueError(f"{name}: the year should be {this_year} or later.")
            goals.append({"key": key, "bucket": bucket, "name": name, "year": year,
                          "amount": _money(str(form.get(f"amount_{key}", "")), name)})
    emergency = bool(form.get("emergency"))
    expenses = _money(str(form.get("monthly_expenses", "")), "Monthly expenses") if emergency else None
    return {"goals": goals, "emergency": emergency, "expenses": expenses}


def read_comfort(form) -> dict:
    raw = str(form.get("drop", ""))
    return {"drop": int(raw) if raw in {str(d) for d in DROPS} else None}


def read_split(form) -> dict:
    raw = {k: str(form.get(k, "")).strip() for k in PARTS}
    if not any(raw.values()):
        return {"split": None}
    if not all(v == "" or (v.isascii() and v.isdigit()) for v in raw.values()):
        raise ValueError("Use whole percentages, such as 60.")
    split = {k: int(v or 0) for k, v in raw.items()}
    total = sum(split.values())
    if total == 0:
        return {"split": None}
    if total != 100:
        raise ValueError(f"The split adds up to {total}%. It needs to be 100%, or leave it empty to skip.")
    return {"split": split}


def read_accounts(form) -> dict:
    out = {}
    for key, (label, _) in ACCOUNTS.items():
        if form.get(f"has_{key}"):
            out[key] = {"balance": _money(str(form.get(f"balance_{key}", "")), label) if key in WITH_BALANCE else None}
    for key in WITH_TRACK:
        number = str(form.get(f"symbol_{key}", "")).strip()
        if key in out and number:
            if not re.fullmatch(r"[0-9]{1,10}", number):
                raise ValueError(f"{ACCOUNTS[key][0]}: pick a track from the suggestions, or type its fund number.")
            out[key]["symbol"] = number
        if key in out:
            out[key]["deposit"] = _money(str(form.get(f"deposit_{key}", "")), ACCOUNTS[key][0])
    if "bank" in out:
        bucket = str(form.get("bank_bucket", ""))
        out["bank"]["bucket"] = bucket if bucket in ("emergency", "short_term") else "emergency"
    return {"accounts": out}


READERS = {"goals": read_goals, "comfort": read_comfort, "split": read_split, "accounts": read_accounts}


def bad_year_drop(split: dict) -> int:
    return round(sum(split[k] * BAD_YEAR[k] for k in PARTS) / 100)


def places(draft: dict) -> list[str]:
    """Where the funds step can put a fund: what was picked, or the investment account."""
    picked = draft.get("accounts") or {}
    return [p for p, key in (("long_term", "broker"), ("ira", "ira")) if key in picked] or ["long_term"]


def read_fund(conn, form, draft: dict) -> dict:
    symbol = str(form.get("symbol", "")).strip().upper()[:40]
    kind, place = str(form.get("kind", "")), str(form.get("place", "")) or places(draft)[0]
    if kind not in PARTS or place not in PLACES:
        raise ValueError("Choose what kind of fund it is and where it's held.")
    if not symbol:
        raise ValueError("Type the fund's number or ticker.")
    try:
        units = logic.parse_number(str(form.get("units", "")), logic.MAX_UNITS)
    except ValueError:
        units = 0.0
    if units <= 0:
        raise ValueError(f"{symbol}: type how many units you have.")
    funds = draft.get("funds", [])
    if len(funds) >= MAX_FUNDS:
        raise ValueError("That's the most setup can take. Add the rest from Accounts.")
    found = lookup.lookup(conn, symbol, place)
    symbol = found.get("symbol", symbol)
    if any(f["symbol"] == symbol and f["place"] == place for f in funds):
        raise ValueError(f"{symbol} is already on the list.")
    if any((a["symbol"].upper(), held_in(a)) == (symbol, place) for a in imported(conn)):
        raise ValueError(f"{symbol} was already added from your broker file.")
    if not found["found"] and not lookup.LOOKUP_LIKE.fullmatch(symbol):
        raise ValueError("Pick a fund from the suggestions, or type its number or ticker.")
    if not found["found"] and draft.get("unsure") != symbol:
        draft["unsure"] = symbol
        raise ValueError(f"We couldn't find {symbol}. Check the number or ticker. If it's right, add it once more and we'll keep it.")
    source = found["price_source"] if found["found"] else lookup.infer_source(symbol, place)
    if source not in PRICE_FETCHERS:
        raise ValueError(f"{symbol} has no daily price, so units can't value it. Add it from Accounts with its balance.")
    return {"symbol": symbol, "kind": kind, "place": place, "units": units, "source": source,
            "name": found.get("name") or symbol, "found": found["found"], "currency": found.get("currency", "ILS"),
            "market": found.get("exposure_market", ""), "exposure_currency": found.get("exposure_currency", "")}


def targets(draft: dict) -> list[float]:
    """Each fund's starting target %, in the order of draft["funds"]. The funds of one type
    share its part exactly, down to the last hundredth, so a full set adds up to 100."""
    funds, split = draft.get("funds", []), draft.get("split")
    out = [0.0] * len(funds)
    if not split:
        return out
    for place in PLACES:
        for kind in PARTS:
            same = [i for i, f in enumerate(funds) if (f["place"], f["kind"]) == (place, kind)]
            for n, i in enumerate(same):
                cents, extra = divmod(split[kind] * 100, len(same))
                out[i] = (cents + (1 if n < extra else 0)) / 100
    return out


def write_answers(conn, draft: dict, user_name: str) -> None:
    """The goals and settings, and the end of setup, in one go."""
    with transaction(conn):
        for g in draft.get("goals", []):
            conn.execute("INSERT INTO goals (id, name, bucket, target_amount, target_date) VALUES (new_id(), ?, ?, ?, ?)",
                         (g["name"], g["bucket"], g["amount"] or 0, f"{g['year']}-12-31" if g["year"] else None))
        if draft.get("expenses"):
            set_setting(conn, "monthly_expenses", str(draft["expenses"]))
        if draft.get("drop"):
            set_setting(conn, "comfort_drop_pct", str(draft["drop"]))
        if draft.get("split"):
            set_setting(conn, "long_term_split", json.dumps(draft["split"]))
        _close(conn, user_name, "setup_finished")


def _close(conn, user_name: str, action: str) -> None:
    set_setting(conn, "setup_done", date.today().isoformat())  # alerts.py: no nagging about months before this
    conn.execute("DELETE FROM settings WHERE key = 'setup_draft'")
    audit(conn, user_name, action)


def summary(draft: dict, from_file: set = frozenset()) -> list[tuple[str, str, str]]:
    """(what, answer, step to edit it) for the last screen."""
    def named(bucket):
        out = []
        for g in draft.get("goals", []):
            if g["bucket"] == bucket:
                extra = " ".join(x for x in (logic.fmt_money(g["amount"]) if g["amount"] else "",
                                             f"by {g['year']}" if g["year"] else "") if x)
                out.append(g["name"] + (f" ({extra})" if extra else ""))
        return ", ".join(out) or "None picked"
    def account(key):  # one that holds funds is made of them, so without any there is nothing to create
        place = {"broker": "long_term", "ira": "ira"}.get(key)
        empty = place and not any(f["place"] == place for f in draft.get("funds", []))
        note = "already added from your broker file" if place in from_file else "nothing to save until you add its funds"
        return ACCOUNTS[key][0] + (f" ({note})" if empty else "")
    split, accounts, funds = draft.get("split"), draft.get("accounts") or {}, draft.get("funds", [])
    emergency = "Not now"
    if draft.get("emergency"):
        emergency = f"Yes, expenses of {logic.fmt_money(draft['expenses'])} a month" if draft.get("expenses") else "Yes"
    return [
        ("Emergency fund", emergency, "goals"),
        ("Short-term goals", named("short_term"), "goals"),
        ("Long-term goals", named("long_term"), "goals"),
        ("Drop you could sit through", f"Up to {draft['drop']}%" if draft.get("drop") else "Skipped", "comfort"),
        ("Long-term split", ", ".join(f"{PARTS[k]} {v}%" for k, v in split.items() if v) if split else "Skipped", "split"),
        ("Accounts", ", ".join(account(k) for k in accounts) or "None yet", "accounts"),
        ("Funds", f"{len(funds)} added" if funds else "None yet", "funds"),
    ]


def add_routes(app, conn, current_user, render, new_account) -> None:
    def go(step: str, error: str = "", typed: dict | None = None) -> RedirectResponse:
        query = urlencode({"step": step, **({"error": error} if error else {}), **(typed or {})})
        return RedirectResponse(f"/setup?{query}", status_code=303)

    def draft_or_none() -> dict | None:
        if not is_open(conn):
            return None
        draft = load(conn) or {}
        if draft.get("funds"):  # one typed here before the broker file brought it in
            have = {(a["symbol"].upper(), held_in(a)) for a in imported(conn)}
            draft["funds"] = [f for f in draft["funds"] if (f["symbol"], f["place"]) not in have]
        return draft

    @app.get("/setup", response_class=HTMLResponse)
    def setup_page(request: Request, step: str = "", error: str = "", user=Depends(current_user)):
        draft = draft_or_none()
        if draft is None:
            return RedirectResponse("/", status_code=303)
        step = step if step in ORDER else "welcome"
        goals = {g["key"]: g for g in draft.get("goals", [])}
        fund_targets = targets(draft)
        split = draft.get("split")
        return render(
            request, "setup.html", user, step=step, error=error[:300], draft=draft, steps=STEPS,
            number=list(STEPS).index(step) + 1 if step in STEPS else None,
            back=None if step == "welcome" else "welcome" if step == "goals" else ORDER[ORDER.index(step) - 1],
            GOALS=GOALS, goals=goals, DROPS=DROPS, PARTS=PARTS, BAD_YEAR=BAD_YEAR, ACCOUNTS=ACCOUNTS,
            WITH_BALANCE=WITH_BALANCE, WITH_TRACK=WITH_TRACK, PLACES=PLACES, places=places(draft), split=split,
            bad_year=bad_year_drop(split) if split else None,
            funds=[{**f, "n": n, "target": fund_targets[n]} for n, f in enumerate(draft.get("funds", []))],
            summary=summary(draft, {held_in(a) for a in imported(conn)}) if step == "review" else [],
            imported=[a for a in imported(conn) if a["shares"]],
        )

    @app.post("/setup/funds")
    async def setup_funds(request: Request, user=Depends(current_user)):
        # The lookup waits on other sites, so everything after the form runs off the event loop.
        return await run_in_threadpool(add_or_remove, await request.form(), user)

    def add_or_remove(form, user):
        draft = draft_or_none()
        if draft is None:
            return RedirectResponse("/", status_code=303)
        funds = draft.setdefault("funds", [])
        remove = str(form.get("remove", ""))
        if remove:
            draft["funds"] = [f for f in funds if f"{f['place']}:{f['symbol']}" != remove]
        else:
            try:
                funds.append(read_fund(conn, form, draft))
            except ValueError as exc:
                if draft.get("unsure") != (load(conn) or {}).get("unsure"):
                    _save(conn, draft)  # a number that wasn't found is taken the second time
                return go("funds", str(exc))
        _save(conn, draft)
        return go("funds")

    @app.post("/setup/skip")
    def setup_skip(user=Depends(current_user)):
        if is_open(conn):
            with transaction(conn):
                _close(conn, user["name"], "setup_skipped")
        return RedirectResponse("/", status_code=303)

    @app.post("/setup/finish")
    def setup_finish(user=Depends(current_user)):
        draft = draft_or_none()
        if draft is None:
            return RedirectResponse("/", status_code=303)
        if not draft.get("understood"):  # the step links can jump past the first step
            return go("goals", UNDERSTOOD)
        # Each account is saved exactly as the Accounts page would. What is in is noted as
        # it goes, so trying again after a problem never adds anything twice.
        written = draft.setdefault("written", [])
        # A new app has no exchange rates until the daily job runs, and a fund in dollars
        # would show as worth nothing until then.
        if any(estimates.fx_rate(conn, f["currency"], date.today().isoformat()) is None for f in draft.get("funds", [])):
            jobs.update_fx(conn)
        to_save = []
        for key, acc in (draft.get("accounts") or {}).items():
            if key in WITH_BALANCE:
                balance = acc["balance"]
                fields = {"name": ACCOUNTS[key][0], "bucket": acc.get("bucket", key),
                          "balance": "" if balance is None else f"{balance / 100:.2f}"}
                if acc.get("deposit") is not None:
                    fields["monthly_deposit"] = f"{acc['deposit'] / 100:.2f}"
                if acc.get("symbol"):
                    track = track_list.find(conn, acc["symbol"], key)
                    fields.update(symbol=acc["symbol"], name=track["name"] if track else fields["name"],
                                  # Blank: saving the account then looks the number up in both datasets.
                                  price_source=track["source"] if track else "")
                to_save.append((f"account:{key}", fields))
        for f, target in zip(draft.get("funds", []), targets(draft)):
            to_save.append((f"{f['place']}:{f['symbol']}", {
                "name": f["name"], "bucket": f["place"], "price_source": f["source"], "symbol": f["symbol"],
                "currency": f["currency"], "shares": logic.plain_number(f["units"]), "target_pct": f"{target:g}",
                "exposure_market": f["market"], "exposure_currency": f["exposure_currency"]}))
        for key, fields in to_save:
            if key in written:
                continue
            try:
                new_account(user, **fields)
            except HTTPException as exc:
                return go("review", f"{fields['name']}: {exc.detail}")
            written.append(key)
            _save(conn, draft)
        write_answers(conn, draft, user["name"])
        return RedirectResponse("/", status_code=303)

    @app.post("/setup/{step}")
    async def setup_save(step: str, request: Request, user=Depends(current_user)):
        draft = draft_or_none()
        if draft is None:
            return RedirectResponse("/", status_code=303)
        if step not in READERS:
            raise HTTPException(404)
        form = await request.form()
        try:
            answers = READERS[step](form)
            if step == "goals" and not draft.get("understood"):
                if not form.get("understood"):
                    raise ValueError(UNDERSTOOD)
                answers["understood"] = True
        except ValueError as exc:
            # A refused split goes back into its boxes; it's never saved in the draft.
            return go(step, str(exc), {k: str(form.get(k, ""))[:10] for k in PARTS} if step == "split" else None)
        _save(conn, {**draft, **answers})
        return go("review" if form.get("then") == "review" else ORDER[ORDER.index(step) + 1])
