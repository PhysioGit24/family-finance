"""Public market data. No logins, no personal data is sent anywhere: each request asks
only for a public price, rate or fund return.

Every fetcher returns plain rows and raises SourceError on any problem; the daily job
records the failure and keeps the last good value.
"""
import csv
import functools
import io
import json
import math
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, datetime, timedelta, timezone

USER_AGENT = "Mozilla/5.0 (alloc daily job)"
TIMEOUT = 30
MAX_BYTES = 50_000_000  # the largest real answers are a few MB

# The complete set of price_source values an account/holding can have. "" means no
# daily estimate. gemelnet/pensianet/maya symbols are fund or security numbers
# (digits only); yahoo symbols are tickers.
PRICE_SOURCES = {"", "yahoo", "gemelnet", "pensianet", "maya"}
DIGIT_SYMBOL_SOURCES = {"gemelnet", "pensianet", "maya"}
# Sources that fetch a per-unit price (currency, [(date, price)]) - stored as
# market_data kind 'price'. The rest (gemelnet/pensianet) fetch a monthly % return
# instead - stored as kind 'monthly_return'. Maps to the *name* of the fetch
# function (not the function itself), so callers do getattr(sources, name) and
# monkeypatching sources.fetch_price in tests still takes effect.
PRICE_FETCHERS = {"yahoo": "fetch_price", "maya": "fetch_maya"}


class SourceError(Exception):
    pass


def _shaped(fn):
    """Valid JSON of the wrong shape is a failed source like any other, not a crash."""
    @functools.wraps(fn)
    def run(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (AttributeError, TypeError, KeyError, IndexError, ArithmeticError, RecursionError) as exc:
            raise SourceError(f"{fn.__name__}: unexpected response ({type(exc).__name__})") from exc
    return run


def _sane(rows: list[tuple]) -> list[tuple]:
    """Rows are (date or month, ..., value). Leaves out a value that can't be a price or a rate
    (zero, negative, NaN, absurd) and a date that hasn't come yet; a bad date raises ValueError."""
    last = (datetime.now(timezone.utc) + timedelta(days=1)).date().isoformat()  # Israel is ahead of UTC
    out = []
    for row in rows:
        day = row[0]
        date.fromisoformat(day if len(day) != 7 else day + "-01")
        if 0 < row[-1] < 1e12 and day <= last[:len(day)]:
            out.append(row)
    return out


class Budget:
    """Limits for lookups someone is waiting on: a short timeout per call, one deadline for
    all of them, and no second call to a host that didn't answer."""

    def __init__(self, timeout: float = 8, total: float = 45):
        self.timeout, self.deadline, self.dead = timeout, time.monotonic() + total, set()


_budget: ContextVar[Budget | None] = ContextVar("budget", default=None)


@contextmanager
def limited(budget: Budget):
    token = _budget.set(budget)
    try:
        yield
    finally:
        _budget.reset(token)


def _fetch(url: str, headers: dict | None = None, body: dict | None = None) -> str:
    """The response text of a GET, or of a JSON POST when there is a body."""
    req = urllib.request.Request(url, data=None if body is None else json.dumps(body).encode(), headers={
        "User-Agent": USER_AGENT, "Accept": "application/json", **({"Content-Type": "application/json"} if body else {}), **(headers or {})})
    host = urllib.parse.urlsplit(url).netloc
    budget, timeout = _budget.get(), TIMEOUT
    if budget:
        timeout = min(budget.timeout, budget.deadline - time.monotonic())
        if host in budget.dead or timeout <= 0:
            raise SourceError(f"{host}: gave up")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(MAX_BYTES + 1)
            # read(n), unlike read(), says nothing about an answer cut off before its promised length
            if len(raw) > MAX_BYTES or getattr(resp, "length", 0):
                raise ValueError("answer too large or cut off")
            return raw.decode("utf-8")
    except Exception as exc:
        # a 4xx is about this symbol; anything else means the host is not answering
        code = exc.code if isinstance(exc, urllib.error.HTTPError) else None
        if budget and (code is None or code >= 500 or code == 429):
            budget.dead.add(host)
        raise SourceError(f"{host}: {exc}") from exc


def _get_json(url: str, headers: dict | None = None, body: dict | None = None):
    text = _fetch(url, headers, body)
    try:
        return json.loads(text)
    except (ValueError, RecursionError) as exc:
        raise SourceError(f"{urllib.parse.urlsplit(url).netloc}: {exc}") from exc


# ---- Bank of Israel representative exchange rates ---------------------------

BOI_URL = "https://boi.org.il/PublicApi/GetExchangeRates"


@_shaped
def parse_boi(data: dict) -> list[tuple[str, str, float]]:
    """-> [(date, currency, ILS per unit)]"""
    out = []
    for r in data.get("exchangeRates", []):
        unit = r.get("unit") or 1
        when = (r.get("lastUpdate") or "")[:10]
        if r.get("key") and r.get("currentExchangeRate") and when:
            out.append((when, r["key"].upper(), float(r["currentExchangeRate"]) / float(unit)))
    out = _sane(out)
    if not out:
        raise SourceError("Bank of Israel: no rates in response")
    return out


@_shaped
def fetch_fx() -> list[tuple[str, str, float]]:
    return parse_boi(_get_json(BOI_URL))


# ---- Prices for funds and ETFs with a ticker (Yahoo Finance chart endpoint) ---
# Full history, weekly: enough to judge a long-running fund (like an S&P 500 ETF) by its
# actual track record, not just the last few months. Only the first and last price of
# the series are used for the historical-yield estimate, so weekly resolution is plenty.
# query1 and query2 are independent Yahoo hosts serving the same data: trying both guards
# against a transient per-host problem (not against Yahoo itself being down).

YAHOO_HOSTS = ["query1.finance.yahoo.com", "query2.finance.yahoo.com"]
YAHOO_PATH = "/v8/finance/chart/{symbol}?range=max&interval=1wk"


@_shaped
def parse_yahoo(data: dict) -> tuple[str, list[tuple[str, float]]]:
    """-> (currency, [(date, close)])"""
    try:
        result = data["chart"]["result"][0]
        currency = str(result["meta"].get("currency") or "")
        stamps = result.get("timestamp") or []
        closes = result["indicators"]["quote"][0]["close"]
    except (KeyError, IndexError, TypeError) as exc:
        raise SourceError(f"Yahoo: unexpected response ({exc})")
    rows = [
        (datetime.fromtimestamp(t, timezone.utc).date().isoformat(), float(c))
        for t, c in zip(stamps, closes) if c is not None
    ]
    rows = _sane(rows)
    if not rows:
        raise SourceError("Yahoo: no prices in response")
    return currency, rows


# Twelve Data (twelvedata.com): a real second provider, not just another Yahoo host.
# Needs your own free API key (FD_TWELVEDATA_KEY) since keyless providers get scraped
# into putting up bot challenges (see Stooq). Only tried when Yahoo fails outright.

TWELVEDATA_URL = "https://api.twelvedata.com/time_series?symbol={symbol}&interval=1week&outputsize=5000&apikey={key}"


@_shaped
def parse_twelvedata(data: dict) -> tuple[str, list[tuple[str, float]]]:
    """-> (currency, [(date, close)])"""
    if data.get("status") == "error":
        raise SourceError(f"Twelve Data: {data.get('message', 'unknown error')}")
    try:
        currency = str(data["meta"].get("currency") or "")
        rows = sorted({(v["datetime"][:10], float(v["close"])) for v in data["values"]})
    except (KeyError, TypeError, ValueError) as exc:
        raise SourceError(f"Twelve Data: unexpected response ({exc})")
    rows = _sane(rows)
    if not rows:
        raise SourceError("Twelve Data: no prices in response")
    return currency, rows


@_shaped
def fetch_price_twelvedata(symbol: str) -> tuple[str, list[tuple[str, float]]]:
    key = os.environ.get("FD_TWELVEDATA_KEY")
    if not key:
        raise SourceError("Twelve Data: FD_TWELVEDATA_KEY is not set")
    url = TWELVEDATA_URL.format(symbol=urllib.parse.quote(symbol), key=urllib.parse.quote(key))
    return parse_twelvedata(_get_json(url))


def _first_text(data, keys: tuple[str, ...]) -> str:
    """The first non-empty string under any of `keys` (case-insensitive) in a dict,
    or in the first item of a list. The undocumented endpoints name things
    differently, so a fund's name is looked for rather than assumed."""
    if isinstance(data, list):
        data = data[0] if data and isinstance(data[0], dict) else {}
    if not isinstance(data, dict):
        return ""
    lower = {k.lower(): v for k, v in data.items()}
    for key in keys:
        v = lower.get(key.lower())
        if isinstance(v, str) and v.strip():
            return v.strip()
    return ""


@_shaped
def parse_yahoo_name(data: dict) -> str:
    try:
        meta = data["chart"]["result"][0]["meta"]
    except (KeyError, IndexError, TypeError):
        return ""
    return _first_text(meta, ("longName", "shortName"))


@_shaped
def fetch_price_info(symbol: str) -> dict:
    """{"name", "currency", "rows"}; the name is blank when Yahoo doesn't give one."""
    errors = []
    for host in YAHOO_HOSTS:
        try:
            data = _get_json(f"https://{host}{YAHOO_PATH.format(symbol=urllib.parse.quote(symbol))}")
            currency, rows = parse_yahoo(data)
            return {"name": parse_yahoo_name(data), "currency": currency, "rows": rows}
        except SourceError as exc:
            errors.append(str(exc))
    if os.environ.get("FD_TWELVEDATA_KEY"):
        try:
            currency, rows = fetch_price_twelvedata(symbol)
            return {"name": "", "currency": currency, "rows": rows}
        except SourceError as exc:
            errors.append(str(exc))
    raise SourceError("; ".join(errors))


@_shaped
def fetch_price(symbol: str) -> tuple[str, list[tuple[str, float]]]:
    info = fetch_price_info(symbol)
    return info["currency"], info["rows"]


# ---- Maya (TASE's public data site): Israeli securities and mutual funds ------
# No key. Two different, undocumented endpoints depending on what the number is:
# a tradable security (stock/ETF - most TASE-listed funds) or a mutual fund ("קרן
# נאמנות"). Tried in that order since securities are the common case here. Always
# ILS; a security's CloseRate and a mutual fund's sellPrice are both agorot.

MAYA_SECURITY_URL = "https://api.tase.co.il/api/security/historyeod"
MAYA_FUND_URL = "https://maya.tase.co.il/api/v1/funds/mutual/{symbol}/history"
MAYA_HISTORY_DAYS = 45  # one page of daily closes; plenty for "today's price"


TASE_HEADERS = {"Cache-Control": "no-cache", "referer": "https://www.tase.co.il/"}
TASE_LIST_URL = "https://api.tase.co.il/api/content/searchentities?lang={lang}"
MAYA_HEADERS = {"referer": "https://maya.tase.co.il/"}


@_shaped
def parse_tase_list(he: list, en: list) -> list[dict]:
    """TASE's searchable securities -> funds, ETFs and stocks only."""
    if not isinstance(he, list) or not isinstance(en, list):
        raise SourceError("TASE list: unexpected response")
    # Yahoo knows only the English ticker; the Hebrew list's Smb is a Hebrew one
    tickers = {str(r["Id"]): r.get("Smb") or "" for r in en if isinstance(r, dict) and "Id" in r}
    names = {str(r["Id"]): r.get("Name") or "" for r in en if isinstance(r, dict) and "Id" in r}
    rows = []
    for r in he:
        if not isinstance(r, dict) or r.get("Id") is None or not r.get("Name"):
            continue
        try:
            typ = int(r.get("Type"))
        except (TypeError, ValueError):
            continue
        sub = r.get("SubTypeDesc") or ""
        if typ == 4:
            kind = "fund"
        elif typ == 1 and sub.startswith(("קרן סל", "קרן חוץ")):
            kind = "etf"
        elif typ == 1 and sub == "מניות":
            kind = "stock"
        else:
            continue
        number = str(r["Id"])
        rows.append({"number": number, "name_he": r["Name"], "name_en": names.get(number, ""),
                     "symbol": r.get("Smb") or "", "symbol_en": tickers.get(number, ""), "kind": kind, "isin": r.get("ISIN") or ""})
    return rows


@_shaped
def parse_maya_fees(data: dict) -> tuple[float, float]:
    """-> (yearly fee in percent, share abroad 0-1)"""
    try:
        fee = sum(float(data[k] or 0) for k in ("managementFee", "trusteeFee", "variableFee"))
    except (TypeError, KeyError, ValueError) as exc:
        raise SourceError("Maya: unexpected fees response") from exc
    if not 0 <= fee < 20:  # also rejects NaN
        raise SourceError(f"Maya: implausible fee {fee}")
    # isInternational is false even for S&P 500 funds; mixed funds ('אחר') hold foreign stocks too; counted as fully abroad so they don't outrank pure foreign funds
    major = (data.get("classification") or {}).get("major")
    return fee, 1.0 if major in ('מניות בחו"ל', "אחר") else 0.0


@_shaped
def fetch_maya_fees(number: str, kind: str) -> tuple[float, float]:
    path = "etf" if kind == "etf" else "mutual"
    return parse_maya_fees(_get_json(f"https://maya.tase.co.il/api/v1/funds/{path}/{urllib.parse.quote(number)}", MAYA_HEADERS))


@_shaped
def fetch_tase_list() -> list[dict]:
    return parse_tase_list(*(_get_json(TASE_LIST_URL.format(lang=lang), TASE_HEADERS) for lang in (0, 1)))


@_shaped
def parse_maya_security(data: dict) -> list[tuple[str, float]]:
    """-> [(date, close price in ILS)]"""
    rows = []
    for r in data.get("Items", []):
        close, trade_date = r.get("CloseRate"), r.get("TradeDate")
        if close is None or not trade_date:
            continue
        d, m, y = trade_date.split("/")  # DD/MM/YYYY
        rows.append((f"{y}-{m}-{d}", close / 100))  # CloseRate is agorot
    rows = _sane(rows)
    if not rows:
        raise SourceError("Maya: no security prices in response")
    return sorted(set(rows))


def _maya_security(symbol: str, first: date, last: date) -> dict:
    return _get_json(MAYA_SECURITY_URL, TASE_HEADERS, {
        "oId": symbol, "dFrom": first.isoformat(), "dTo": last.isoformat(), "pageNum": 1, "pType": "8", "TotalRec": 1, "lang": "1"})


@_shaped
def parse_maya_fund(data: list) -> list[tuple[str, float]]:
    """-> [(date, unit price in ILS)]"""
    rows = []
    for r in data:
        price, trade_date = r.get("sellPrice"), r.get("tradeDate")
        if price is None or not trade_date:
            continue
        rows.append((trade_date[:10], float(price) / 100))  # sellPrice is agorot
    rows = _sane(rows)
    if not rows:
        raise SourceError("Maya: no fund prices in response")
    return sorted(set(rows))


def _maya_fund(symbol: str, first: date, last: date) -> list[tuple[str, float]]:
    data = _get_json(MAYA_FUND_URL.format(symbol=urllib.parse.quote(symbol)), MAYA_HEADERS, {
        "pageNumber": 1, "pageSize": 30, "period": 4,  # 4 = CUSTOM, needs fromDate/toDate
        "fromDate": f"{first}T00:00:00.000Z", "toDate": f"{last}T00:00:00.000Z"})
    if not isinstance(data, list):
        raise SourceError("Maya: unexpected fund response")
    return parse_maya_fund(data)


@_shaped
def fetch_maya(symbol: str) -> tuple[str, list[tuple[str, float]]]:
    today = datetime.now(timezone.utc).date()
    first = today - timedelta(days=MAYA_HISTORY_DAYS)
    try:
        return "ILS", parse_maya_security(_maya_security(symbol, first, today))
    except SourceError as sec_err:
        try:
            return "ILS", _maya_fund(symbol, first, today)
        except SourceError as fund_err:
            raise SourceError(f"{sec_err}; {fund_err}")


YAHOO_TASE_PATH = "/v8/finance/chart/{symbol}?range=1mo&interval=1d"


@_shaped
def fetch_yahoo_tase(ticker: str) -> tuple[str, list[tuple[str, float]]]:
    """Maya's backup, in ILS. Yahoo only: Twelve Data could resolve the ticker to something else.
    Daily bars, because a weekly one is dated at the week's start but holds a later close."""
    path = YAHOO_TASE_PATH.format(symbol=urllib.parse.quote(ticker.replace(".", "-") + ".TA"))
    errors = []
    for host in YAHOO_HOSTS:
        try:
            currency, rows = parse_yahoo(_get_json(f"https://{host}{path}"))
            if currency not in ("ILA", "ILS"):
                raise SourceError(f"Yahoo: {ticker} is quoted in {currency or 'no currency'}, not ILA or ILS")
            return "ILS", [(d, v / 100 if currency == "ILA" else v) for d, v in rows]
        except SourceError as exc:
            errors.append(str(exc))
    raise SourceError("; ".join(errors))


# ---- One past day's price and exchange rate, for a purchase date ------------------

PAST_WINDOW_DAYS = 10  # far enough back to cross any holiday


def _closing_by(rows: list[tuple[str, float]], day: str) -> float:
    """The close on `day`, else the last one before it, else the first after it."""
    before = [r for r in rows if r[0] <= day]
    if not rows:
        raise SourceError(f"no price around {day}")
    return (max(before) if before else min(rows))[1]


@_shaped
def parse_maya_adjusted(data: dict) -> list[tuple[str, float]]:
    """Like parse_maya_security, in today's units: TASE leaves old closes as they were, so
    a fund later split 100 to 1 looks 100 times dearer. Its adjusted close shows the split
    (and small dividend corrections, which are left out)."""
    factors = {}
    for r in data.get("Items", []):
        close, adjusted = r.get("CloseRate"), r.get("AdjustmentRate")
        if close and adjusted and r.get("TradeDate"):
            d, m, y = r["TradeDate"].split("/")
            ratio = close / adjusted
            factors[f"{y}-{m}-{d}"] = round(ratio) if ratio > 1.5 else 1 / round(1 / ratio) if ratio < 0.67 else 1
    return [(d, price / factors.get(d, 1)) for d, price in parse_maya_security(data)]


@_shaped
def fetch_range_on(source: str, symbol: str, day: str) -> tuple[str, float, float | None, float | None]:
    """-> (currency, close, low, high) for one of today's units. The close is the nearest one
    to `day`; low and high are of `day` itself, None when there are none."""
    on = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    start, end = on - timedelta(days=PAST_WINDOW_DAYS), on + timedelta(days=PAST_WINDOW_DAYS)
    quoted = urllib.parse.quote(symbol)
    if source == "yahoo":
        path = (f"/v8/finance/chart/{quoted}?period1={int(start.timestamp())}"
                f"&period2={int(end.timestamp())}&interval=1d")
        for i, host in enumerate(YAHOO_HOSTS):
            try:
                data = _get_json(f"https://{host}{path}")
                currency, rows = parse_yahoo(data)
                return (currency, _closing_by(rows, day), *_yahoo_range(data, day))
            except SourceError:
                if i == len(YAHOO_HOSTS) - 1:
                    raise
    if source != "maya":
        raise SourceError(f"no past prices from {source or 'nowhere'}")
    first, last = start.date(), end.date()
    low = high = None
    try:
        data = _maya_security(symbol, first, last)
        rows = parse_maya_adjusted(data)
        y, m, d = day.split("-")
        for r in data["Items"]:
            if r.get("TradeDate") == f"{d}/{m}/{y}" and r.get("CloseRate") and r.get("LowRate") and r.get("HighRate"):
                close = dict(rows).get(day)
                if close and 0 < r["LowRate"] <= r["HighRate"] < 1e12:
                    scale = close / r["CloseRate"]  # agorot, and the same split correction as the close
                    low, high = r["LowRate"] * scale, r["HighRate"] * scale
    except SourceError:
        rows = _maya_fund(symbol, first, last)  # a mutual fund has one price a day
    return "ILS", _closing_by(rows, day), low, high


def _yahoo_range(data: dict, day: str) -> tuple[float | None, float | None]:
    try:
        result = data["chart"]["result"][0]
        quote = result["indicators"]["quote"][0]
        for t, low, high in zip(result["timestamp"], quote["low"], quote["high"]):
            if low and high and 0 < low <= high < 1e12 and datetime.fromtimestamp(t, timezone.utc).date().isoformat() == day:
                return float(low), float(high)
    except (KeyError, IndexError, TypeError):
        pass
    return None, None


@_shaped
def fetch_price_on(source: str, symbol: str, day: str) -> tuple[str, float]:
    """-> (currency, price of one of today's units on `day`)."""
    return fetch_range_on(source, symbol, day)[:2]


BOI_SERIES_URL = ("https://edge.boi.gov.il/FusionEdgeServer/sdmx/v2/data/dataflow/BOI.STATISTICS/EXR/1.0/"
                  "RER_{currency}_ILS?startperiod={start}&endperiod={end}&format=csv")


@_shaped
def parse_boi_series(text: str) -> list[tuple[str, float]]:
    rows = [(r.get("TIME_PERIOD"), r.get("OBS_VALUE")) for r in csv.DictReader(io.StringIO(text))]
    return sorted(_sane([(d, float(v)) for d, v in rows if d and v]))


@_shaped
def fetch_fx_on(currency: str, day: str) -> float:
    """Bank of Israel's shekel rate for one unit of `currency` on a past day."""
    on = datetime.strptime(day, "%Y-%m-%d")
    url = BOI_SERIES_URL.format(currency=urllib.parse.quote(currency), start=(on - timedelta(days=PAST_WINDOW_DAYS)).date(),
                                end=on.date())
    return _closing_by(parse_boi_series(_fetch(url, {"Accept": "*/*"})), day)


# ---- Fund/security name lookup, for suggesting a name on the add/edit form --
# Best-effort only: None (never an exception) on any failure, since this is a
# convenience suggestion and must never block saving a fund.

MAYA_SECURITY_NAME_URL = "https://api.tase.co.il/api/company/securitydata"
MAYA_FUND_NAME_URL = "https://maya.tase.co.il/api/v1/funds/mutual/{symbol}"


def _maya_name(url: str, headers: dict) -> str:
    try:
        return _first_text(_get_json(url, headers), ("LongName", "Name"))
    except SourceError:
        return ""


@_shaped
def fetch_maya_name(symbol: str) -> str | None:
    """A security's or mutual fund's real name by its number: securities first, the common case."""
    query = urllib.parse.urlencode({"securityId": symbol, "lang": 0})
    return (_maya_name(f"{MAYA_SECURITY_NAME_URL}?{query}", TASE_HEADERS)
            or _maya_name(MAYA_FUND_NAME_URL.format(symbol=urllib.parse.quote(symbol)), MAYA_HEADERS) or None)


# ---- Gemel-Net / Pensia-Net monthly returns (data.gov.il open data) ---------
# Published by the Capital Market Authority. Columns as published there:
# FUND_ID, REPORT_PERIOD (YYYYMM), MONTHLY_YIELD (percent).

CKAN = "https://data.gov.il/api/3/action"
DATASETS = {"gemelnet": "gemelnet", "pensianet": "pensia-net"}
RETURN_MONTHS = 36


@_shaped
def resource_ids(source: str) -> list[str]:
    """The datastore resources holding a fund's monthly data, newest first. data.gov.il splits
    each dataset by years (1999-2022, 2023, 2024-today, ...), so the latest returns are only in
    the last ones. A single one can be pinned with FD_GEMELNET_RESOURCE / FD_PENSIANET_RESOURCE."""
    pinned = os.environ.get(f"FD_{source.upper()}_RESOURCE")
    if pinned:
        return [pinned]
    data = _get_json(f"{CKAN}/package_show?" + urllib.parse.urlencode({"id": DATASETS[source]}))
    resources = [r for r in data.get("result", {}).get("resources", []) if r.get("datastore_active")]
    # The dataset also lists a "changes to the format" sheet; the data resources are named "נתוני ...".
    data_only = [r for r in resources if "שינויים" not in (r.get("name") or "")]
    ids = [r["id"] for r in (data_only or resources)]
    if not ids:
        raise SourceError(f"data.gov.il: no {source} dataset found")
    return ids[::-1]


@_shaped
def _fund_data(source: str, fund_id: str) -> dict:
    """data.gov.il records for one fund, newest first, reaching back through older resources
    until there are enough months. -> {"result": {"records": [...]}}"""
    records = []
    for rid in resource_ids(source):
        params = {
            "resource_id": rid,
            "filters": json.dumps({"FUND_ID": int(fund_id)}),
            "sort": "REPORT_PERIOD desc",
            "limit": RETURN_MONTHS,
        }
        records += _get_json(f"{CKAN}/datastore_search?" + urllib.parse.urlencode(params)).get("result", {}).get("records", [])
        if len(records) >= RETURN_MONTHS:
            break
    return {"result": {"records": records}}


def _field(row: dict, name: str):
    for k, v in row.items():
        if k.upper() == name:
            return v
    return None


@_shaped
def parse_fund_returns(data: dict) -> list[tuple[str, float]]:
    """-> [(YYYY-MM, monthly return %)]"""
    out = []
    for r in data.get("result", {}).get("records", []):
        period, value = _field(r, "REPORT_PERIOD"), _field(r, "MONTHLY_YIELD")
        if period is None or value in (None, ""):
            continue
        p = str(int(float(period)))
        month = f"{p[:4]}-{p[4:6]}"
        date.fromisoformat(month + "-01")
        if -100 < float(value) < 1000 and month <= date.today().isoformat()[:7]:
            out.append((month, float(value)))
    if not out:
        raise SourceError("data.gov.il: no monthly returns for this fund")
    return sorted(set(out))


@_shaped
def fetch_fund_returns(source: str, fund_id: str) -> list[tuple[str, float]]:
    return parse_fund_returns(_fund_data(source, fund_id))


@_shaped
def fetch_fund_info(source: str, fund_id: str) -> dict:
    """A Gemel-Net / Pensia-Net fund's name and manager plus its monthly returns:
    {"name", "manager", "rows"}. Used when adding a fund by its number."""
    data = _fund_data(source, fund_id)
    rows = parse_fund_returns(data)
    records = data["result"]["records"]
    return {"name": _first_text(records, ("FUND_NAME",)),
            "manager": _first_text(records, ("MANAGING_CORPORATION", "CONTROLLING_CORPORATION")),
            "rows": rows}


TRACK_FIELDS = ("FUND_ID", "FUND_NAME", "MANAGING_CORPORATION", "FUND_CLASSIFICATION", "SPECIALIZATION",
                "SUB_SPECIALIZATION", "REPORT_PERIOD", "MONTHLY_YIELD", "YIELD_TRAILING_3_YRS", "YIELD_TRAILING_5_YRS")


@_shaped
def parse_tracks(records: list[dict]) -> list[dict]:
    """One row per fund in the latest month (a fund missing from it has closed). The datasets
    publish 3 and 5-year cumulative returns; 12 months is compounded from the monthly ones."""
    funds, periods = {}, set()
    for r in records:
        number, period = _field(r, "FUND_ID"), _field(r, "REPORT_PERIOD")
        if number is None or period is None:
            continue
        funds.setdefault(str(int(number)), {})[int(period)] = r
        periods.add(int(period))
    year = sorted(periods)[-12:]

    def number_or_none(value):
        number = None if value in (None, "") else float(value)
        return number if number is not None and math.isfinite(number) else None

    out = []
    for number, months in funds.items():
        last = months.get(year[-1])
        if not last:
            continue
        text = {k: str(_field(last, k.upper()) or "").strip() for k in ("fund_name", "managing_corporation",
                "fund_classification", "specialization", "sub_specialization")}
        yields = [number_or_none(_field(months[p], "MONTHLY_YIELD")) if p in months else None for p in year]
        r12 = None
        in_a_row = len(year) == 12 and (year[-1] // 100 - year[0] // 100) * 12 + year[-1] % 100 - year[0] % 100 == 11
        if in_a_row and None not in yields:
            r12 = round((math.prod(1 + y / 100 for y in yields) - 1) * 100, 2)
        out.append({"number": number, "name": text["fund_name"], "manager": text["managing_corporation"],
                    "classification": text["fund_classification"], "specialization": text["specialization"],
                    "sub_specialization": text["sub_specialization"], "period": f"{year[-1] // 100}-{year[-1] % 100:02d}",
                    "r12": r12, "r36": number_or_none(_field(last, "YIELD_TRAILING_3_YRS")),
                    "r60": number_or_none(_field(last, "YIELD_TRAILING_5_YRS"))})
    return out


@_shaped
def fetch_tracks(source: str) -> list[dict]:
    """Every open fund in a dataset, reaching into older resources until there are 12 months."""
    records = []
    for rid in resource_ids(source):
        # Pensia-Net has no specialization columns, and asking for a missing one fails.
        fields = [f for f in TRACK_FIELDS if source == "gemelnet" or "SPECIALIZATION" not in f]
        params = {"resource_id": rid, "fields": ",".join(fields), "sort": "REPORT_PERIOD desc", "limit": 15000}
        records += _get_json(f"{CKAN}/datastore_search?" + urllib.parse.urlencode(params)).get("result", {}).get("records", [])
        if len({_field(r, "REPORT_PERIOD") for r in records}) >= 12:
            break
    return parse_tracks(records)


# ---- Central Bureau of Statistics: general Consumer Price Index --------------
# Free, keyless. id=120010 is the general CPI, base "2024 average" = 100. Used by
# app/tax.py to turn a nominal shekel gain into a real (inflation-adjusted) one for
# Israeli capital gains tax. A `referer` header isn't required by this endpoint
# (confirmed directly), but a browser-like User-Agent is - the default urllib one
# gets a connection reset.

# Without PageSize only the latest 100 months come back.
CBS_CPI_URL = "https://api.cbs.gov.il/index/data/price?id=120010&format=json&download=false&PageSize=1000"
CBS_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)


@_shaped
def parse_cbs_cpi(data: dict) -> list[tuple[str, float]]:
    """-> [(YYYY-MM, index value)], all on the latest base. CBS gives each month on the
    base in force then; a new base is "year N average = 100", so older values are
    linked by N's average on the old base (within 0.03% of CBS's own calculator)."""
    months = {}
    for series in data.get("month", []):
        for row in series.get("date", []):
            year, month = row.get("year"), row.get("month")
            base = row.get("currBase") or {}
            if year and month and base.get("value") is not None and 0 < float(base["value"]) < 1e12:
                months[year, month] = (base.get("baseDesc", ""), float(base["value"]))
    out, factor, newer = [], 1.0, None
    for (year, month), (desc, value) in sorted(months.items(), reverse=True):
        if newer is not None and desc != newer:
            n = (newer.split() or [""])[0]
            old = [v for (y, _), (d, v) in months.items() if str(y) == n and d == desc]
            if len(old) != 12:  # nothing to link with: fine in the 1950s, never store a mix of bases
                if year >= 1960:
                    raise SourceError(f"CBS: can't link the CPI base before {year + 1}")
                break
            factor *= 1200 / sum(old)
        newer = desc
        out.append((f"{year:04d}-{month:02d}", value * factor))
    if not out:
        raise SourceError("CBS: no CPI values in response")
    return _sane(out[::-1])


@_shaped
def fetch_cbs_cpi() -> list[tuple[str, float]]:
    return parse_cbs_cpi(_get_json(CBS_CPI_URL, {"User-Agent": CBS_USER_AGENT}))
