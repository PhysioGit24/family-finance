import asyncio
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import sqlite3
import sys
import tempfile
import time
from contextlib import asynccontextmanager, closing, suppress
from urllib.parse import parse_qs, quote, urlencode, urlsplit
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markupsafe import Markup
from starlette.background import BackgroundTask
from starlette.exceptions import HTTPException as AnyHTTPException
from starlette.middleware.sessions import SessionMiddleware

from . import i18n
from . import alerts, auth, backup, brokers, calculator, charts, db, estimates, exposure, funds_list, gains, history, logic, lookup, makeup, planner, projection, returns, riseup, setup, tax, track_list, watch, year as year_module
from . import portfolio as pm
from .charts import band_chart, percents, pie_chart, year_bars, stacked_bar
from .db import BUCKETS, audit, transaction
from . import sources
from .sources import DIGIT_SYMBOL_SOURCES, PRICE_FETCHERS, PRICE_SOURCES

HERE = Path(__file__).parent

CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)


def _secret_key() -> str:
    key = os.environ.get("FD_SECRET_KEY")
    path = os.environ.get("FD_SECRET_KEY_FILE")
    if not key and path:
        key = Path(path).read_text().strip() if os.path.isfile(path) else ""
        if not key:
            raise RuntimeError(f"FD_SECRET_KEY_FILE is set to {path}, but that file is missing or empty.")
    if key:
        return key
    # None given: make one on the first start and keep it next to the database.
    made = Path(db.db_path()).with_name("secret_key")
    if made.exists() and not made.read_text().strip():  # an empty key would sign every cookie with nothing
        made.unlink()
    if not made.exists():
        made.parent.mkdir(parents=True, exist_ok=True)
        with open(os.open(made, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as f:
            f.write(secrets.token_hex(32))
    return made.read_text()


def _err(exc: Exception) -> str:
    return urlencode({"error": str(exc)})


class NotSignedIn(Exception):
    pass


# Checked by the browser before a form is sent, so a typo is pointed out where it was made and
# nothing typed is lost. logic.parse_money and parse_number are the real check.
_RULE = 'pattern="[\\s\\u2066]*₪?\\s*(\\d{1,3}(,\\d{3})+|\\d+)(\\.\\d{%s})?[\\s\\u2069]*" title="%s"'
MONEY_RULE = Markup(_RULE % ("1,2", "An amount such as 1,250 or 12.50"))
NUMBER_RULE = Markup(_RULE % ("1,", "A number such as 12 or 12.5"))
# The same checks, with their message in Hebrew; render() hands a Hebrew page these instead.
HE_RULES = {"MONEY_RULE": Markup(_RULE % ("1,2", i18n.HE["An amount such as 1,250 or 12.50"])),
            "NUMBER_RULE": Markup(_RULE % ("1,", i18n.HE["A number such as 12 or 12.5"]))}


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


def _whatif_query_num(request: Request, name: str, default: float) -> float:
    """A GET query param as a float, clamped nowhere here (each caller clamps to
    its own sane range) - just falls back to `default` for anything unparseable,
    so a hand-edited or stale URL can never 500."""
    raw = request.query_params.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def retirement_whatif(request: Request, conn, proj: dict) -> dict:
    """The /retirement page's what-if sliders - age/monthly savings/monthly pension
    deposits/real return, read from the query string (so it works without
    JavaScript - app/static/whatif.js mirrors this same future_value() math only
    to update the numbers live while dragging). Never writes to settings."""
    totals = estimates.bucket_totals(conn)
    pension_balance = sum(totals.get(b, (0, False))[0] for b in ("pension", "hishtalmut"))
    savings_balance = totals.get("long_term", (0, False))[0]  # already includes IRA (same bucket internally)
    expected_rate = proj["scenarios"][1]["rate"]  # "Expected", whichever basis produced it
    default_monthly_savings = planner.recent_monthly(conn, "long_term")
    default_monthly_pension = projection.monthly_deposits(conn)
    factor = float(db.get_setting(conn, "pension_conversion_factor") or 200)

    years = int(_clamp(_whatif_query_num(request, "age", proj["years"]), 0, max(60, proj["years"])))
    monthly_savings = round(_clamp(_whatif_query_num(request, "monthly", default_monthly_savings / 100), 0, max(100_000, default_monthly_savings / 100)) * 100)
    monthly_pension = round(_clamp(_whatif_query_num(request, "pension_monthly", default_monthly_pension / 100), 0, max(100_000, default_monthly_pension / 100)) * 100)
    rate = _clamp(_whatif_query_num(request, "rate", expected_rate * 100), min(0, expected_rate * 100), max(8, expected_rate * 100)) / 100

    pension_total = projection.future_value(pension_balance, monthly_pension, years, rate)
    savings_total = projection.future_value(savings_balance, monthly_savings, years, rate)
    total = pension_total + savings_total
    current_plan_total = (
        projection.future_value(pension_balance, default_monthly_pension, proj["years"], expected_rate)
        + projection.future_value(savings_balance, default_monthly_savings, proj["years"], expected_rate)
    )
    return {
        "years": years, "monthly_savings": monthly_savings, "monthly_pension": monthly_pension, "rate": rate,
        "factor": factor, "pension_balance": pension_balance, "savings_balance": savings_balance,
        # The sliders reach past the present plan, whatever it is.
        "max_years": max(60, proj["years"]), "min_rate": min(0, math.floor(expected_rate * 100)), "max_rate": max(8, math.ceil(expected_rate * 100)),
        # Twice the plan, ₪5,000 at least, in the buttons' ₪500 steps; never short of the asked amount.
        "max_savings": math.ceil(max(500_000, 2 * default_monthly_savings, monthly_savings) / 50_000) * 500,
        "max_pension": max(20_000, math.ceil(monthly_pension / 100_000) * 1_000),
        "total": total, "income": projection.retirement_income(pension_total, savings_total, factor),
        "withdrawal_rate": projection.WITHDRAWAL_RATE,
        "current_plan_total": current_plan_total, "difference": total - current_plan_total,
        "chart": band_chart(projection.chart_series(
            pension_balance, monthly_pension, savings_balance, monthly_savings, years,
            [(name, rate + r - projection.SCENARIOS[1][1]) for name, r in projection.SCENARIOS]))
        if years > 0 else None,
    }


def create_app(watch_updater: bool = False) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        task = asyncio.create_task(watch.run(conn, one_at_a_time)) if watch_updater else None
        yield
        if task:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.filters["money"] = logic.fmt_money
    templates.env.filters["pct"] = logic.fmt_pct
    templates.env.globals["_"] = i18n.gettext
    templates.env.globals["LANGUAGES"] = i18n.LANGUAGES
    templates.env.globals["JS_WORDS"] = i18n.JS
    templates.env.globals["current_lang"] = i18n.current_lang
    templates.env.filters["units"] = logic.fmt_units
    templates.env.filters["money_input"] = logic.fmt_money_input
    templates.env.filters["unit_price"] = logic.fmt_unit_price
    templates.env.filters["months"] = i18n.translated(logic.fmt_months)
    templates.env.filters["month_label"] = i18n.translated(logic.fmt_month_label)
    templates.env.filters["date_label"] = i18n.translated(logic.fmt_date_label)
    templates.env.filters["tr"] = i18n.tr_filter
    templates.env.filters["and_list"] = i18n.and_list
    templates.env.filters["tr_points"] = i18n.tr_points
    templates.env.globals["BUCKETS"] = BUCKETS
    templates.env.globals["MONEY_RULE"] = MONEY_RULE
    templates.env.globals["NUMBER_RULE"] = NUMBER_RULE
    templates.env.globals["APP_NAME"] = db.app_name()
    templates.env.globals["GROUPS"] = pm.GROUPS
    templates.env.globals["year_bars"] = year_bars
    templates.env.globals["EXPOSURE_MARKETS"] = exposure.EXPOSURE_MARKETS
    templates.env.globals["MAKEUP_PROFILES"] = makeup.PROFILES
    templates.env.globals["SOURCE_LABELS"] = lookup.SOURCE_LABELS
    templates.env.globals["CALC_PORTFOLIOS"] = calculator.PORTFOLIOS
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")

    marker = os.environ.get("FD_DATA_MARKER")
    if marker and not os.path.exists(marker):
        raise RuntimeError(f"{marker} is missing: the encrypted data volume is not mounted. Run deploy/unlock.sh")
    if urlsplit(auth.origin()).hostname != auth.rp_id():
        raise RuntimeError(f"FD_ORIGIN ({auth.origin()}) and FD_RP_ID ({auth.rp_id()}) don't match, so nobody could sign in. "
                           "FD_RP_ID is the name in FD_ORIGIN, without https:// or a port.")
    conn = db.connect()
    db.init(conn)
    gains.set_up(conn)
    # The phone version (web/): the database is on the person's own device, so there is one user and no sign-in.
    local = db.local_mode()
    templates.env.globals["LOCAL_MODE"] = local
    templates.env.globals["prices_on"] = db.prices_on  # called per page: the phone turns it on after create_app
    if local and sys.platform != "emscripten" and urlsplit(auth.origin()).hostname != "testserver":
        raise RuntimeError("FD_LOCAL=1 turns off sign-in and is only for the phone version. Remove it on a server.")
    if local and not conn.execute("SELECT 1 FROM users LIMIT 1").fetchone():
        with transaction(conn):
            picked = os.environ.get("FD_LANGUAGE")  # web/boot.py: the choice made on the first screen
            conn.execute("INSERT INTO users (id, name, created_at, language) VALUES (new_id(), 'Me', ?, ?)",
                         (db.now(), picked if picked in i18n.LANGUAGES else "he"))
            audit(conn, "Me", "local_user_created")

    def user_of(request: Request) -> dict | None:
        if local:
            return dict(conn.execute("SELECT id, name, language FROM users ORDER BY id LIMIT 1").fetchone())
        return auth.session_user(request)

    # Two users, tiny load: handling one request at a time keeps every transaction simple and safe.
    one_at_a_time = asyncio.Lock()
    app.state.lock = one_at_a_time  # the broker upload lets go of it while it waits on the network

    @app.middleware("http")
    async def guard(request: Request, call_next):
        # Same-origin check on every state-changing request (CSRF defence on top of SameSite=strict).
        # Only our own name (or loopback, for the health check) is accepted: stops DNS rebinding.
        host = (request.headers.get("host") or "").rsplit(":", 1)[0].strip("[]")
        if host not in (auth.rp_id(), "127.0.0.1", "localhost", "::1"):
            return PlainTextResponse("Unknown host.", status_code=421)
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            sent = request.headers.get("origin")
            if sent != auth.origin():
                return PlainTextResponse("Cross-origin request blocked.", status_code=403)
        if local and (request.url.path.split("/")[1] in ("login", "register", "auth", "passkeys")
                      or request.url.path.startswith(("/settings/riseup", "/settings/export/"))):
            return PlainTextResponse("Not Found", status_code=404)
        request.state.db = conn
        # Static assets never touch `conn`, so they don't need to queue behind
        # whatever dynamic request is currently holding the lock.
        if request.url.path.startswith("/static/") or request.url.path == "/healthz":
            response = await call_next(request)
        else:
            async with one_at_a_time:
                # One deadline for all the lookups of a request, so a site that hangs can't hold the lock for minutes.
                with sources.limited(sources.Budget()):
                    response = await call_next(request)
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        # "no-referrer" would make browsers send "Origin: null" on form posts and break the origin check.
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
        response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        # Static files may be kept, and are asked about each time (304). Their error pages can name the person.
        kept = request.url.path.startswith("/static/") and response.status_code in (200, 304)
        response.headers["Cache-Control"] = "no-cache" if kept else "no-store"
        if auth.origin().startswith("https://"):
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        return response

    # Added after `guard`, so it runs first and request.session is ready inside guard.
    app.state.secret_key = _secret_key()
    app.add_middleware(
        SessionMiddleware,
        secret_key=app.state.secret_key,
        # "__Host-" makes browsers refuse the cookie unless it is Secure, host-only and Path=/.
        session_cookie="__Host-fd_session" if auth.origin().startswith("https://") else "fd_session",
        max_age=auth.SESSION_HOURS * 3600,
        same_site="strict",
        https_only=auth.origin().startswith("https://"),
    )

    @app.exception_handler(NotSignedIn)
    async def to_login(request: Request, exc: NotSignedIn):
        return RedirectResponse("/login", status_code=303)

    @app.exception_handler(logic.LockedError)
    async def locked(request: Request, exc: logic.LockedError):
        return templates.TemplateResponse(request, "error.html", {"user": signed_in(request), "message": str(exc)}, status_code=409)

    def error_page(request: Request, status: int, message: str):
        if request.url.path.startswith(("/auth/", "/funds/lookup", "/funds/search")):  # read by a script
            return JSONResponse({"detail": message}, status_code=status)
        title = "Page not found" if status == 404 else "That didn't work"
        return templates.TemplateResponse(request, "error.html", {"user": signed_in(request), "title": title, "message": message},
                                          status_code=status)

    def signed_in(request: Request) -> dict | None:
        """Whoever is signed in, for an error page in their language; nobody if it can't be told."""
        try:
            return user_of(request)
        except Exception:  # the error may have come before the database or the session was ready
            return None

    @app.exception_handler(AnyHTTPException)
    async def http_error(request: Request, exc: AnyHTTPException):
        message = "There is nothing at this address." if exc.status_code == 404 and exc.detail == "Not Found" else str(exc.detail)
        return error_page(request, exc.status_code, message)

    @app.exception_handler(RequestValidationError)
    async def bad_request(request: Request, exc: RequestValidationError):
        if any(e["loc"][0] == "path" for e in exc.errors()):
            return error_page(request, 404, "There is nothing at this address.")
        return error_page(request, 422, "Something is missing from the form: " + ", ".join(
            str(e["loc"][-1]).replace("_", " ") for e in exc.errors()) + ".")

    @app.exception_handler(OverflowError)
    async def too_large(request: Request, exc: OverflowError):
        return error_page(request, 400, "That number is too large.")

    @app.exception_handler(sqlite3.OperationalError)
    async def database_trouble(request: Request, exc: sqlite3.OperationalError):
        # Only trouble that can pass. "no such table" is a bug: it stays a crash, which the phone version watches for.
        if getattr(exc, "sqlite_errorcode", 0) & 0xff not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_READONLY,
                                                              sqlite3.SQLITE_FULL, sqlite3.SQLITE_IOERR, sqlite3.SQLITE_CANTOPEN):
            raise exc
        print(f"database: {exc}", file=sys.stderr)
        conn.rollback()  # a write made outside transaction() must not stay open
        return error_page(request, 503, "The app couldn't read its data right now. Try again in a minute."
                          if request.method in ("GET", "HEAD") else "That couldn't be saved right now. Try again in a minute.")

    def current_user(request: Request) -> dict:
        user = user_of(request)
        if not user:
            request.session.clear()
            raise NotSignedIn()
        return user

    app.state.current_user = current_user

    def remember_language(response: RedirectResponse, language: str) -> RedirectResponse:
        """The cookie the screens before sign-in read, so signing out keeps the language."""
        # A constant, not the posted text, goes into the header (callers already checked LANGUAGES).
        response.set_cookie("lang", "he" if language == "he" else "en", max_age=365 * 24 * 3600, path="/", httponly=True, samesite="lax",
                            secure=auth.origin().startswith("https://"))
        return response

    def save_language(user: dict, language: str) -> None:
        with transaction(conn):
            conn.execute("UPDATE users SET language = ? WHERE id = ?", (language, user["id"]))
            audit(conn, user["name"], "language_changed", {"language": language})

    def render(request, name, user, **ctx):
        rules = HE_RULES if i18n.lang_of(user) == "he" else {}
        as_of = pm.prices_as_of(conn)  # the banner's "Updated" date
        stale = bool(as_of) and as_of < (date.today() - timedelta(days=4)).isoformat()
        return templates.TemplateResponse(request, name, {"user": user, "today": date.today().isoformat(),
                                                          "updated": as_of, "updated_stale": stale, **rules, **ctx})

    app.include_router(auth.router)

    @app.get("/manifest.json")
    def manifest():
        name = db.app_name()
        return JSONResponse({
            "name": name, "short_name": name if len(name) <= 12 else name.split()[-1][:12], "start_url": "/", "display": "standalone",
            "background_color": "#111714", "theme_color": "#111714",
            "icons": [{"src": "/static/icon.svg", "sizes": "any", "type": "image/svg+xml"},
                      {"src": "/static/icon-maskable.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"}]}, media_type="application/manifest+json")

    database = Path(db.db_path()).resolve().as_uri() + "?mode=ro"

    @app.get("/healthz")
    def healthz():
        # Its own connection: the shared one may be busy, and it still answers after the file is gone.
        try:
            with closing(sqlite3.connect(database, uri=True, timeout=1)) as probe:
                probe.execute("SELECT 1 FROM settings LIMIT 1").fetchone()
        except sqlite3.Error:
            return PlainTextResponse("database unavailable", status_code=503)
        return PlainTextResponse("ok")

    @app.get("/login", response_class=HTMLResponse)
    def login_page(request: Request):
        new = not conn.execute("SELECT 1 FROM credentials LIMIT 1").fetchone()
        return templates.TemplateResponse(request, "login.html", {"user": None, "new_install": new})

    @app.get("/register", response_class=HTMLResponse)
    def register_page(request: Request, code: str = ""):
        return templates.TemplateResponse(request, "register.html", {
            "user": None, "code": code, "valid": auth._valid_invite(conn, code) is not None})

    @app.post("/language")
    def language_pick(request: Request, language: str = Form(""), next_path: str = Form("", alias="next")):
        """The switch on the sign-in and first setup screens; needs no sign-in."""
        if language not in i18n.LANGUAGES:
            raise HTTPException(400, "Unknown language.")
        # Only back to a page that has the switch: the address is ours, never the posted text.
        page, _, query = next_path.partition("?")
        target = {"/login": "/login", "/register": "/register", "/setup": "/setup"}.get(page, "/login")
        if target == "/register" and (code := parse_qs(query).get("code")):
            target += "?" + urlencode({"code": code[0]})
        if user := user_of(request):  # during setup someone is already signed in
            save_language(user, language)
        return remember_language(RedirectResponse(target, status_code=303), language)

    # ---- overview ------------------------------------------------------------

    OVERVIEW_RANGES = {"1m": ("1M", 30), "1y": ("1Y", 365), "all": ("All", None), "retire": ("Retirement", None)}

    def map_tiles(funds: list[dict], lang: str, more_href: str) -> list[dict]:
        """Today's map: one tile per fund, sized by value and shaded by today's price change,
        labelled with what it invests in. Tiles too small to read are one "+N more" tile."""
        funds = [m for m in funds if m["fund"].value > 0]
        total = sum(m["fund"].value for m in funds)

        def layout(items):
            return list(zip(items, charts.treemap([m["fund"].value for m in items], 358, 240))) if items else []

        def texts(m):
            """What a tile can say, best first: what it invests in, else its ticker (never a fund number)."""
            if m.get("other"):
                return [m["fund"].name]
            label, manager = m["short"]
            symbol = m["fund"].symbol
            return [" ".join(filter(None, (i18n.t(label, lang), manager)))] + ([symbol] if symbol and not symbol.isdigit() else [])

        def fit(m, w, h):
            return any(charts.tile_label(t, w, h) for t in texts(m))

        placed = layout(funds)
        tiny = [m for m, (x, y, w, h) in placed if not fit(m, w, h) and w * h < 2000]
        if len(tiny) > 1:
            rest = [m for m in funds if m not in tiny]
            other = {"fund": SimpleNamespace(name=i18n.t("+{n} more", lang, n=len(tiny)), symbol="", value=sum(m["fund"].value for m in tiny)),
                     "href": more_href, "change": None, "other": True}
            placed = layout(sorted(rest + [other], key=lambda m: -m["fund"].value))
        tiles = []
        for m, (x, y, w, h) in placed:
            c = m["change"] or 0
            shade = "flat" if abs(c) < 0.25 else ("up" if c > 0 else "down") + str(1 if abs(c) < 0.5 else 2 if abs(c) < 1 else 3)
            # The page's CSS clamps and hides the text by the tile's real size.
            label = next((t for t in texts(m) if charts.tile_label(t, w, h)), texts(m)[0])
            # Percentages of the 358×240 box, so the text keeps its own pixel size.
            box = {k: round(v * 100 / side, 2) for k, v, side in (("x", x, 358), ("y", y, 240), ("w", w, 358), ("h", h, 240))}
            tiles.append({**m, **box, "shade": shade, "of_total": round(m["fund"].value * 100 / total), "label": label})
        return tiles

    @app.get("/", response_class=HTMLResponse)
    def overview(request: Request, user=Depends(current_user)):
        if setup.is_fresh(conn):
            return RedirectResponse("/setup", status_code=303)
        q = request.query_params
        chosen_range = q.get("range") if q.get("range") in OVERVIEW_RANGES else "1y"
        values = estimates.current_values(conn)
        locked = pm.locked_ids(conn)
        active = {r["id"] for r in conn.execute("SELECT id FROM accounts WHERE active = 1")}
        ours = sum(v for i, (v, _) in values.items() if i in active - locked)

        # The chart on top: savings (entered and estimated) over a week to all time, or the pension
        # projection (Cautious/Expected/Strong) out to retirement.
        proj = None
        if chosen_range == "retire":
            proj = projection.retirement(conn, values=values)
            chart = band_chart(proj["chart"]) if proj["chart"] else None
        else:
            points = projection.value_history(conn, days=OVERVIEW_RANGES[chosen_range][1], values=values,
                                              exclude=locked)
            if len(points) == 1:  # first day with data: a flat line that grows from here
                points = points * 2
            chart = band_chart({"Savings": points}) if points else None
        # "+₪X today" and "+₪X this month" under the hero, from the same line as the chart.
        timeline = projection.savings_timeline(conn, exclude=locked)
        # One change: since the last approved month, or this month's before any was approved.
        approved = conn.execute("SELECT MAX(approved_at) FROM sessions WHERE status = 'approved'").fetchone()[0]
        approved_on = approved and datetime.fromisoformat(approved).astimezone().date().isoformat()  # stored in UTC
        before = [p for p in timeline if approved and p[0] <= approved_on]
        if before:
            since, value = before[-1]
            changes = [{"label": None, "since": since, "amount": ours - value}] if ours != value else []
        else:
            changes = history.changes(timeline, ours, date.today())[-1:]
        year_card = year_module.offered_year(date.today())
        if year_card and not year_module.has_data(conn, year_card):
            year_card = None
        # Whoever didn't finish (or skip) setup is told once who did.
        set_up_by = conn.execute("SELECT user FROM audit_log WHERE action IN ('setup_finished', 'setup_skipped') "
                                 "ORDER BY id DESC LIMIT 1").fetchone()
        welcome = None
        if (set_up_by and set_up_by["user"] != user["name"] and not db.get_setting(conn, f"welcomed:{user['id']}")
                # Someone who has done more than sign in already knows the app.
                and not conn.execute("SELECT 1 FROM audit_log WHERE user = ? AND action NOT IN "
                                     "('passkey_registered', 'login', 'logout')", (user["name"],)).fetchone()):
            welcome = set_up_by["user"]
            with transaction(conn):
                db.set_setting(conn, f"welcomed:{user['id']}", date.today().isoformat())
        any_estimate = any(is_est for i, (v, is_est) in values.items() if i not in locked)

        liquid = pm.liquidity(conn, values)
        parts = [("Available now", liquid["available"], "Emergency fund and short-term savings"),
                 ("Invested, can sell", liquid["invested"], "Long-term savings and unlocked Hishtalmut funds"),
                 ("Locked", liquid["locked"], "Pension, IRA and Hishtalmut funds still locked")]
        values_by_part = [p[1] for p in parts]
        bar = stacked_bar(values_by_part)

        return render(
            request, "overview.html", user,
            liquidity=list(zip(parts, percents(values_by_part))) if bar else None, bar=bar, unlocks=liquid["unlocks"], undated=liquid["undated"],
            has_items=bool(conn.execute("SELECT 1 FROM net_items WHERE active = 1").fetchone()), **passkey_notices(user),
            alerts=alerts.display(conn),
            ranges=OVERVIEW_RANGES, chosen_range=chosen_range,
            chart=chart, proj=proj, changes=changes, any_estimate=any_estimate,
            ours=ours,
            plans=planner.goal_plans(conn), ticker=pm.ticker(conn),
            year_card=year_card, setup_open=setup.is_open(conn), welcome=welcome,
        )

    @app.get("/more", response_class=HTMLResponse)
    def more_page(request: Request, user=Depends(current_user)):
        return render(request, "more.html", user)

    # ---- monthly session -----------------------------------------------------

    @app.get("/session")
    def session_now(request: Request, user=Depends(current_user)):
        step = request.query_params.get("step")
        suffix = f"?step={step}" if step in SESSION_STEPS else ""
        return RedirectResponse(f"/session/{logic.current_month()}{suffix}", status_code=303)

    def _month(month: str) -> str:
        # One spelling per month ("2026-1" would be a second January), and none that hasn't begun.
        if not re.fullmatch(r"20\d\d-(0[1-9]|1[0-2])", month, re.ASCII) or month > logic.current_month():
            raise HTTPException(404, "There is no session for that month.")
        return month

    SESSION_STEPS = {"balances": "Balances", "amount": "Amount", "split": "Split", "buy": "Buy", "approve": "Approve"}

    def manual_funds(values):
        """Funds whose balance only changes when it's typed in: no units to price them.
        Pension and Hishtalmut are here too; their monthly return only estimates between entries."""
        latest = logic.latest_balances(conn)
        rows = []
        for acc in conn.execute(
            "SELECT * FROM accounts WHERE active = 1 AND shares IS NULL "
            "AND id NOT IN (SELECT account_id FROM holdings WHERE active = 1) ORDER BY bucket, name"
        ):
            last = latest.get(acc["id"])
            v = values.get(acc["id"])
            rows.append({"acc": acc, "group": pm.group_of(acc) or acc["bucket"], "last": last,
                         "estimate": v[0] if v and v[1] else None})
        return rows

    def usual_monthly() -> int:
        """The average deposit over recent approved months (withdrawals don't lower it)."""
        return round(conn.execute(
            "SELECT COALESCE(AVG(savings_amount), 0) FROM (SELECT savings_amount FROM sessions "
            "WHERE status = 'approved' ORDER BY month DESC LIMIT ?)", (planner.RECENT_MONTHS,)).fetchone()[0])

    def unusual(savings: int) -> bool:
        """Over three times the recent average, or more than all the savings there are."""
        usual = usual_monthly()
        total = sum(s.balance for s in logic.bucket_summaries(conn) if s.key != "pension")
        return bool((usual and savings > 3 * usual) or (total and savings > total))

    @app.get("/session/{month}", response_class=HTMLResponse)
    def session_page(request: Request, month: str, user=Depends(current_user)):
        session = logic.get_session(conn, _month(month))
        alloc = logic.allocations(conn, session["id"])
        _, hints = logic.suggested_allocation(conn, session["savings_amount"])
        if not alloc:
            alloc = {logic.DEFAULT_DESTINATION: session["savings_amount"]}
        taken = logic.withdrawals(conn, session["id"])
        usual = usual_monthly()
        # The same "Your goals need" figure as the Goals page.
        goals_need = sum(p.monthly_needed for p in planner.goal_plans(conn)
                         if p.months_left and p.status not in ("past_due", "unreachable"))
        last = conn.execute("SELECT savings_amount FROM sessions WHERE status = 'approved' AND month < ? "
                            "ORDER BY month DESC LIMIT 1", (month,)).fetchone()
        saved = logic.plan_saved(conn, session)
        # One step per screen. Without ?step= the session opens where it left off:
        # the amount until one is saved, then the split.
        step = request.query_params.get("step")
        typed = conn.execute("SELECT 1 FROM snapshots WHERE session_id = ? LIMIT 1", (session["id"],)).fetchone()
        approvers = logic.approvers(conn, session["id"])
        funds_to_update = manual_funds(estimates.current_values(conn))
        if step not in SESSION_STEPS:
            # A month with an approval on it (from the two-approval rule) only needs approving.
            step = ("approve" if approvers else "split") if saved or taken else ("amount" if typed or not funds_to_update else "balances")
        if saved and not session["savings_amount"] and step in ("split", "buy"):
            step = "approve"  # ₪0: nothing to split or buy
        if step == "approve" and not saved:
            step = "amount"  # nothing to approve yet
        pending = request.session.pop("unusual", None) if step == "amount" else None
        # RiseUp is called only on the tap that asks for it, never on a plain page open.
        # It is about today's money, so only for the current month while it can still change.
        riseup_on = (month == logic.current_month() and session["status"] != "approved"
                     and bool(conn.execute("SELECT 1 FROM riseup_connection").fetchone()))
        suggested = riseup_error = None
        if riseup_on and step == "amount" and request.query_params.get("riseup") == "1":
            try:
                token, today = riseup.load(conn, app.state.secret_key)["token"], riseup.today()
                suggested = riseup.suggest(*riseup.read(token, today), today, riseup_cushion())
            except riseup.RiseUpError as exc:
                riseup_error = str(exc)
        return render(
            request, "session.html", user, step=step, steps=SESSION_STEPS,
            session=session, alloc=alloc, hints=hints, taken=taken,
            usual=usual, goals_need=goals_need, last=last, saved=saved,
            pending=pending if pending and pending["month"] == month else None,
            calcs=logic.calculator_results(conn, session),
            suggestion=planner.suggest_split(conn, session["savings_amount"]) if session["savings_amount"] else [],
            approvers=approvers, plan=logic.plan_fingerprint(conn, session),
            transfers=[{**dict(t), **logic.transfer_fund(conn, t), "description": logic.isolate_transfer(t["description"])}
                       for t in conn.execute("SELECT * FROM transfers WHERE session_id = ? ORDER BY id", (session["id"],))],
            fund_choices=conn.execute("SELECT id, name FROM accounts WHERE active = 1 AND bucket NOT IN ('pension', 'hishtalmut') "
                                      "AND id NOT IN (SELECT account_id FROM holdings WHERE active = 1) ORDER BY name").fetchall(),
            error=request.query_params.get("error"), funds_to_update=funds_to_update,
            split_buckets=SESSION_ALLOC_BUCKETS,
            new_household=not conn.execute("SELECT 1 FROM sessions WHERE status = 'approved'").fetchone(),
            riseup_on=riseup_on, suggested=suggested, riseup_error=riseup_error,
        )

    @app.post("/session/{month}/balances")
    async def session_balances(request: Request, month: str, user=Depends(current_user)):
        session = logic.get_or_create_session(conn, _month(month))
        form = await request.form()
        try:
            balances = {int(k[4:]): logic.parse_money(str(v)) for k, v in form.items()
                        if k.startswith("acc_") and str(v).strip()}
            logic.save_balances(conn, session, balances, user["name"])
        except ValueError as exc:
            return RedirectResponse(f"/session/{month}?step=balances&{_err(exc)}", status_code=303)
        return RedirectResponse(f"/session/{month}?step=amount", status_code=303)

    SESSION_ALLOC_BUCKETS = ("long_term", "short_term", "emergency")

    @app.post("/session/{month}/plan")
    async def session_plan(request: Request, month: str, user=Depends(current_user)):
        session = logic.get_or_create_session(conn, _month(month))
        form = await request.form()
        if form.get("choice") == "suggested":
            return session_apply_suggestion(month, user)
        try:
            try:
                typed = str(form.get("savings_amount") or "")
                if not typed.strip():
                    raise ValueError
                savings = logic.parse_money(typed)
            except ValueError:
                raise ValueError("Type an amount such as 3,000. To record money taken out, use the toggle below.")
            allocation = {b: logic.parse_money(form.get(f"alloc_{b}")) for b in SESSION_ALLOC_BUCKETS}
            # Long-term savings is the default: anything not placed elsewhere goes there.
            placed = sum(v for b, v in allocation.items() if b != "long_term")
            if not form.get("alloc_long_term", "").strip():
                allocation["long_term"] = max(0, savings - placed)
            if (form.get("next") == "split" and not form.get("confirmed")
                    and savings != session["savings_amount"] and unusual(savings)):
                # Held in the cookie, like the invite link, so the note never lands in a URL.
                request.session["unusual"] = {
                    "month": month, "savings": savings, "remove": form.getlist("withdraw_remove"),
                    "fields": {k: form.get(k, "") for k in ("withdraw_amount", "withdraw_bucket", "withdraw_note")}}
                return RedirectResponse(f"/session/{month}?step=amount", status_code=303)
            withdrawal = None
            if form.get("withdraw_amount", "").strip():
                withdrawal = (form.get("withdraw_bucket", ""), logic.parse_money(form.get("withdraw_amount")),
                              form.get("withdraw_note", "").strip())
            # The amount step sends no split: keep the saved one unless the amount changed.
            kept = None
            if savings == session["savings_amount"] and not any(k.startswith("alloc_") for k in form):
                kept = logic.allocations(conn, session["id"])
                allocation = kept or allocation
            logic.save_plan(conn, session, savings, allocation, {}, form.get("notes", ""), user["name"],
                            withdrawal, set(form.getlist("withdraw_remove")))
        except ValueError as exc:
            back = "amount" if form.get("next") == "split" else "split"
            return RedirectResponse(f"/session/{month}?step={back}&{_err(exc)}", status_code=303)
        next_step = form.get("next") if form.get("next") in SESSION_STEPS else "buy"
        if not savings:
            next_step = "approve"
        # fresh: the split was just filled in, not chosen, so the split step may preselect the suggestion.
        fresh = "&fresh=1" if next_step == "split" and not kept else ""
        return RedirectResponse(f"/session/{month}?step={next_step}{fresh}", status_code=303)

    @app.post("/session/{month}/apply-suggestion")
    def session_apply_suggestion(month: str, user=Depends(current_user)):
        session = logic.get_or_create_session(conn, _month(month))
        alloc = planner.as_allocation(planner.suggest_split(conn, session["savings_amount"]))
        logic.save_plan(
            conn, session, session["savings_amount"], alloc,
            json.loads(session["answers"] or "{}"), session["notes"], user["name"],
        )
        return RedirectResponse(f"/session/{month}?step=buy", status_code=303)

    @app.post("/session/{month}/approve")
    def session_approve(month: str, plan: str = Form(""), user=Depends(current_user)):
        session = logic.get_or_create_session(conn, _month(month))
        if session["status"] != "approved":  # the partner's sheet, still open, or a double tap
            try:
                # An unsaved month has no sheet to be stale, so it gets approve()'s own message.
                if logic.plan_saved(conn, session) and plan != logic.plan_fingerprint(conn, session):
                    raise ValueError("The plan changed since you opened it. Check it and approve again.")
                logic.approve(conn, session, user["id"], user["name"])
            except ValueError as exc:
                return RedirectResponse(f"/session/{month}?step=approve&{_err(exc)}", status_code=303)
        return RedirectResponse(f"/session/{month}?step=approve", status_code=303)

    @app.post("/transfers/{transfer_id}")
    async def transfer_toggle(request: Request, transfer_id: int, user=Depends(current_user)):
        form = await request.form()
        row = conn.execute(
            "SELECT t.*, s.month FROM transfers t JOIN sessions s ON s.id = t.session_id WHERE t.id = ?",
            (transfer_id,),
        ).fetchone()
        if not row:
            raise HTTPException(404)
        units = amount = None
        fund_id = int(form["fund_id"]) if str(form.get("fund_id", "")).isdecimal() else None
        try:
            if str(form.get("units", "")).strip():
                units = logic.parse_number(str(form["units"]), logic.MAX_UNITS)
            if str(form.get("amount", "")).strip():
                amount = logic.parse_money(str(form["amount"]))
        except ValueError:
            return RedirectResponse(f"/session/{row['month']}?error=Check+the+units+and+amount#transfers", status_code=303)
        try:
            logic.mark_transfer(conn, transfer_id, form.get("done") == "1", user["name"], units, amount, fund_id)
        except ValueError:
            return RedirectResponse(f"/session/{row['month']}?error=That+fund+doesn%27t+exist#transfers", status_code=303)
        return RedirectResponse(f"/session/{row['month']}#transfers", status_code=303)

    # ---- decision log & audit --------------------------------------------------

    @app.get("/log", response_class=HTMLResponse)
    def log_page(request: Request, user=Depends(current_user)):
        return render(request, "log.html", user, entries=logic.decision_log(conn))

    @app.get("/audit", response_class=HTMLResponse)
    def audit_page(request: Request, user=Depends(current_user)):
        rows = conn.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT 50").fetchall()
        return render(request, "audit.html", user, rows=rows)

    # ---- retirement, tracks, net worth ---------------------------------------

    @app.get("/retirement", response_class=HTMLResponse)
    def retirement_page(request: Request, user=Depends(current_user)):
        accounts = conn.execute(
            "SELECT * FROM accounts WHERE active = 1 AND bucket IN ('pension', 'hishtalmut') ORDER BY bucket, owner, name"
        ).fetchall()
        proj = projection.retirement(conn)
        whatif = retirement_whatif(request, conn, proj)
        values = estimates.current_values(conn)
        latest = logic.latest_balances(conn)
        totals = {"pension": 0, "hishtalmut": 0}
        funds = []
        for a in accounts:
            v = values.get(a["id"])
            if v:
                totals[a["bucket"]] += v[0]
            liq = projection.hishtalmut_liquidity(a["opened_on"])
            track = track_list.find(conn, a["symbol"], a["bucket"]) if a["price_source"] in track_list.SOURCES else None
            if track and (track["source"] != a["price_source"] or track["r12"] is track["r36"] is track["r60"] is None):
                track = None
            funds.append({"acc": a, "track": track, "value": v[0] if v else None, "is_est": bool(v and v[1]),
                          "last": latest.get(a["id"]), "liq": liq,
                          "unlock": logic.fmt_months(max(1, round(liq["days"] / 30.44))) if liq and not liq["liquid"] else None})
        return render(
            request, "retirement.html", user, funds=funds, totals=totals,
            any_estimate=any(f["is_est"] for f in funds),
            proj=proj, chart=whatif["chart"], whatif=whatif,
        )

    @app.get("/tracks", response_class=HTMLResponse)
    def tracks_page(request: Request, user=Depends(current_user)):
        accounts = conn.execute("SELECT * FROM accounts WHERE active = 1 ORDER BY bucket, name").fetchall()
        values = estimates.current_values(conn)
        total = sum(v for v, _ in values.values()) or 1
        returns = {}
        for a in accounts:
            if a["price_source"] in ("gemelnet", "pensianet") and a["symbol"]:
                rows = conn.execute(
                    "SELECT value FROM market_data WHERE source = ? AND symbol = ? AND kind = 'monthly_return' "
                    "ORDER BY date DESC LIMIT 12", (a["price_source"], a["symbol"]),
                ).fetchall()
                if rows:
                    returns[a["id"]] = {"last": rows[0]["value"], "twelve": (estimates.compound(rows) - 1) * 100, "months": len(rows)}
            elif a["price_source"] == "yahoo" and a["symbol"]:
                rows = conn.execute(
                    "SELECT date, value FROM market_data WHERE source = 'yahoo' AND symbol = ? AND kind = 'price' "
                    "ORDER BY date DESC", (a["symbol"],),
                ).fetchall()
                if len(rows) > 1:
                    cutoff = (datetime.fromisoformat(rows[0]["date"]) - timedelta(days=30)).date().isoformat()
                    month_ago = next((r for r in rows if r["date"] <= cutoff), rows[-1])
                    returns[a["id"]] = {"last": (rows[0]["value"] / month_ago["value"] - 1) * 100, "twelve": None, "months": 0}
        return render(request, "tracks.html", user, accounts=accounts, values=values, total=total,
                      returns=returns)

    @app.get("/networth", response_class=HTMLResponse)
    def networth_page(request: Request, user=Depends(current_user)):
        values = estimates.current_values(conn)
        nw = projection.net_worth(conn, values=values)
        points = projection.net_worth_history(conn, nw["net"])
        tax_summary = tax.portfolio_tax(conn, values=values)
        return render(
            request, "networth.html", user, nw=nw,
            chart=band_chart({"Net worth": points}) if points else None, tax_summary=tax_summary,
            net_worth_after_tax=nw["net"] - tax_summary["pension_value"] - tax_summary["total_tax"],
        )

    @app.get("/returns", response_class=HTMLResponse)
    def returns_page(request: Request, user=Depends(current_user)):
        investable = {k: returns.bucket_returns(conn, k) for k in pm.GROUPS}
        charts = {k: band_chart(v) if (v := returns.value_vs_benchmark_points(conn, k)) else None for k in pm.GROUPS}
        payroll = {k: returns.fund_return(conn, k) for k in ("hishtalmut", "pension")}
        return render(request, "returns.html", user, investable=investable, charts=charts, payroll=payroll)

    @app.get("/exposure", response_class=HTMLResponse)
    def exposure_page(request: Request, user=Depends(current_user)):
        include_pension = request.query_params.get("include_pension", "1") == "1"
        asked = request.query_params.getlist("by")
        chosen = [k for k in exposure.BREAKDOWNS if k in asked] or exposure.DEFAULT_BREAKDOWNS
        values = estimates.current_values(conn)

        def link(pension: bool, by: list[str]) -> str:
            params = [("include_pension", "1" if pension else "0")]
            return "/exposure?" + urlencode(params + ([("by", k) for k in by] if by != exposure.DEFAULT_BREAKDOWNS else []))

        # Each button adds or removes one breakdown; the last one left can't be removed.
        options = [{"label": label, "on": key in chosen,
                    "href": link(include_pension, [k for k in exposure.BREAKDOWNS if (k in chosen) != (k == key)] or [key])}
                   for key, label in exposure.BREAKDOWNS.items()]
        breakdowns = []
        for key in chosen:
            totals = exposure.breakdown(conn, key, include_pension, values=values)
            chart = pie_chart([(label, "", v) for label, v in totals.items()])
            rows = sorted(((label, v) for label, v in totals.items() if v > 0),
                          key=lambda r: (r[0] == "Untagged", r[0] == "Other", -r[1]))
            breakdowns.append({"label": exposure.BREAKDOWNS[key], "chart": chart,
                               "rows": rows if chart and len(rows) > len(chart["slices"]) else []})
        return render(
            request, "exposure.html", user, include_pension=include_pension, options=options, breakdowns=breakdowns,
            with_pension=link(True, chosen), without_pension=link(False, chosen),
            funds=exposure.counted_as(conn, include_pension, values=values),
            has_pension=exposure.has_pension(conn, values),
        )

    @app.get("/year")
    def year_now(user=Depends(current_user)):
        return RedirectResponse(f"/year/{year_module.last_full_year()}", status_code=303)

    @app.get("/year/{year}", response_class=HTMLResponse)
    def year_page(request: Request, year: int, user=Depends(current_user)):
        if not 2000 <= year <= 2100:
            raise HTTPException(404)
        return render(request, "year.html", user, s=year_module.summary(conn, year), CHECKLIST_ITEMS=year_module.CHECKLIST_ITEMS)

    @app.post("/year/{year}/checklist")
    async def year_checklist_save(request: Request, year: int, user=Depends(current_user)):
        form = await request.form()
        checked = {k for k in form if k.startswith("item_")}
        year_module.save_checklist(conn, year, {k[5:] for k in checked})
        with transaction(conn):
            audit(conn, user["name"], "year_checklist_saved", {"year": year})
        return RedirectResponse(f"/year/{year}", status_code=303)

    @app.post("/year/{year}/income")
    def year_income_save(year: int, user=Depends(current_user), income: str = Form("")):
        try:
            value = logic.parse_money(income) if income.strip() else None
        except ValueError:
            raise HTTPException(400, "Income: type an amount such as 250,000.")
        with transaction(conn):
            db.set_setting(conn, f"income_{year}", str(value) if value is not None else "")
            audit(conn, user["name"], "year_income_saved", {"year": year})
        return RedirectResponse(f"/year/{year}", status_code=303)

    @app.post("/networth")
    def networth_save(
        user=Depends(current_user),
        id: int | None = Form(None), name: str = Form(""), kind: str = Form("asset"), value: str = Form(...),
    ):
        try:
            amount = logic.parse_money(value)
        except ValueError:
            raise HTTPException(400, "Value: type an amount such as 1,250,000.")
        with transaction(conn):
            if id and not conn.execute("SELECT 1 FROM net_items WHERE id = ?", (id,)).fetchone():
                raise HTTPException(404)
            if not id:
                if kind not in ("asset", "liability") or not name.strip():
                    raise HTTPException(400, "Name and type are required.")
                cur = conn.execute("INSERT INTO net_items (id, name, kind) VALUES (new_id(), ?, ?)", (name.strip(), kind))
                id = cur.lastrowid
            conn.execute(
                "INSERT INTO net_values (id, item_id, date, value, created_at) VALUES (new_id(), ?, ?, ?, ?)",
                (id, date.today().isoformat(), amount, db.now()),
            )
            audit(conn, user["name"], "net_item_saved", {"item": id})
        return RedirectResponse("/networth", status_code=303)

    # ---- accounts, goals, settings -------------------------------------------

    @app.get("/accounts", response_class=HTMLResponse)
    def accounts_page(request: Request, user=Depends(current_user)):
        rows = conn.execute("SELECT * FROM accounts ORDER BY active DESC, bucket, name").fetchall()
        view = "broker" if request.query_params.get("view") == "broker" else "goal"

        # Keren Hishtalmut and pension stay on the Pension page; these two views cover
        # everything else (emergency, short-term, long-term, IRA).
        investable = [a for a in rows if a["active"] and a["bucket"] not in ("hishtalmut", "pension")]

        # Lightweight goal tiles - the rich pie+legend view lives on /accounts/goal/{key} now.
        goal_tiles = {}
        for key in pm.GROUPS:
            accs = {a["id"]: a for a in pm.group_accounts(conn, key)}
            funds = pm.group_funds(conn, key)
            goal_tiles[key] = {"total": sum(f.value for f in funds), "gl": gains.total(
                [(f.value, accs.get(f.real_id) if f.kind == "account" else None) for f in funds])}

        # Same shape, but by broker - the rich view lives on /accounts/broker/{institution}.
        broker_tiles = {}
        for inst in sorted({(a["institution"] or "Other") for a in investable}):
            accs = {a["id"]: a for a in pm.broker_accounts(conn, inst)}
            funds = pm.broker_funds(conn, inst)
            broker_tiles[inst] = {"total": sum(f.value for f in funds), "gl": gains.total(
                [(f.value, accs.get(f.real_id) if f.kind == "account" else None) for f in funds])}

        # "By goal" shows one bucket at a time (chips to switch), with its funds listed
        # against their targets - the full edit forms stay on /accounts/goal/{key}.
        group = request.query_params.get("g")
        group = group if group in pm.GROUPS else "long_term"
        band = pm.settings(conn)["band_pct"]
        drift_rows = {d["fund"].account_id: d for d in pm.drift(conn, group)} if group in pm.CALC_KEYS else {}
        group_total = goal_tiles[group]["total"]
        wallet_funds, off_band = [], 0
        accounts_by_id = {a["id"]: a for a in rows}
        follows = estimates.all_estimates(conn)
        for f in sorted(pm.group_funds(conn, group), key=lambda f: -f.value):
            share = f.value * 100 / group_total if group_total else 0
            d = drift_rows.get(f.account_id)
            if d and f.target_pct:
                status = "ok" if d["ok"] else ("below" if d["now"] < d["low"] else "above")
                off_band += status != "ok"
                detail = f"{d['now']:.1f}% now · target {f.target_pct:g}%"
            elif f.target_pct:  # a bucket the buy planner doesn't cover can still have targets
                gap = share - f.target_pct
                status = "ok" if abs(gap) <= f.target_pct * band / 100 else "below" if gap < 0 else "above"
                detail = f"{share:.1f}% now · target {f.target_pct:g}%"
            else:
                status, detail = None, f"{share:.0f}% of this bucket"
            acc = accounts_by_id.get(f.real_id) if f.kind == "account" else None
            wallet_funds.append({"fund": f, "share": share, "status": status, "detail": detail, "acc": acc,
                                 "gl": gains.of(f.value, acc) or (gains.since_typed(f.value, follows.get(acc["id"])) if acc else None)})
        # Which of them follow a daily price, and how fresh it is.
        held = [w for w in wallet_funds if w["fund"].value]
        days = gains.price_days(conn, [w["acc"] for w in held if w["acc"]])
        following = [days[w["acc"]["id"]] for w in held if w["acc"] and days[w["acc"]["id"]]
                     and (w["acc"]["shares"] is not None or w["acc"]["id"] in follows)]
        prices = {"oldest": min(following, default=None),
                  "by_hand": [w["fund"].name for w in held if not (w["acc"] and days[w["acc"]["id"]]
                              and (w["acc"]["shares"] is not None or w["acc"]["id"] in follows))]}
        summary = {s.key: s for s in logic.bucket_summaries(conn)}.get(group)
        if group == "emergency":
            expenses = int(db.get_setting(conn, "monthly_expenses") or 0)
            lo, hi = db.get_setting(conn, "emergency_months_min") or "3", db.get_setting(conn, "emergency_months_max") or "4"
            months = group_total / expenses if expenses else None
            hero_note = (f"{months:.1f} months of living costs. Goal: {lo}–{hi}." if months is not None
                         else "Set your monthly living costs in Settings to see how many months this covers.")
            meter = min(100, round(months * 100 / float(hi))) if months is not None and float(hi) else None
        elif summary and summary.percent is not None:
            percent = round(group_total * 100 / summary.target)  # today's value, as on the overview
            hero_note, meter = f"{percent}% of {logic.fmt_money(summary.target)} target.", min(100, percent)
        elif drift_rows:
            hero_note = (f"{off_band} fund{'s are' if off_band != 1 else ' is'} outside the ±{band:g}% band."
                         if off_band else f"Every fund is inside the ±{band:g}% band.")
            meter = None
        else:
            hero_note, meter = f"{len(wallet_funds)} fund{'s' if len(wallet_funds) != 1 else ''}.", None
        if group == "long_term":
            hero_note = "We only ever suggest buying here, so you won't owe tax from this plan. " + hero_note
        elif group == "ira":
            hero_note = "Not taxed; rebalancing by selling is allowed. " + hero_note

        return render(
            request, "accounts.html", user, view=view,
            broker_tiles=broker_tiles, goal_tiles=goal_tiles,
            group=group, wallet_funds=wallet_funds, prices=prices, hero_note=hero_note, meter=meter,
            recorded=request.query_params.get("recorded"),
        )

    @app.get("/funds", response_class=HTMLResponse)
    def funds_page(request: Request, user=Depends(current_user)):
        chosen = request.query_params.get("g")
        chosen = chosen if chosen in pm.MAP_FILTERS else "all"
        rows = pm.map_funds(conn, chosen)
        band = pm.settings(conn)["band_pct"]
        for m in rows:
            target = m["fund"].target_pct
            m["off"] = (m["share"] - target) if target and abs(m["share"] - target) > target * band / 100 else 0
            m["today"] = round(m["fund"].value * m["change"] / (100 + m["change"])) if m["change"] is not None else None
            m["spark"] = charts.sparkline(m["spark"])
        return render(request, "funds.html", user, rows=rows, tiles=map_tiles(rows, i18n.lang_of(user), f"/funds?g={chosen}"), maps=pm.MAP_FILTERS, chosen=chosen, band=band,
                      total=sum(m["fund"].value for m in rows), today_total=sum(m["today"] or 0 for m in rows))

    def plan_key(group: str, amount: int) -> str:
        """Keyed hash, so the log can spot a repeat without keeping the amount."""
        return hmac.new(app.state.secret_key.encode(), f"{group}:{amount}".encode(), hashlib.sha256).hexdigest()[:16]

    def recorded_today(group: str, amount: int) -> int:
        """How many times a plan for this portfolio and amount was recorded in the last day."""
        since = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat(timespec="seconds")
        return sum(json.loads(r["detail"]).get("plan") == plan_key(group, amount) for r in conn.execute(
            "SELECT detail FROM audit_log WHERE action = 'plan_recorded' AND ts > ?", (since,)))

    @app.post("/accounts/record-plan")
    def accounts_record_plan(user=Depends(current_user), group: str = Form(...), amount: str = Form(...),
                             plan_index: int = Form(0, ge=0), again: int = Form(0)):
        """"Record as bought": the plan shown on the Calculator, applied to each fund's units,
        balance and money invested, as if each line had been ticked off."""
        if group not in pm.CALC_KEYS:
            raise HTTPException(400, "Unknown portfolio.")
        try:
            money = logic.parse_money(amount)
            if again != recorded_today(group, money):  # pressed twice, or Back and pressed again: ask
                return RedirectResponse(f"/calculator?{urlencode({'portfolio': group, 'amount': amount})}#result", status_code=303)
            plan = pm.calculate(conn, group, money).plans[plan_index]
        except (ValueError, IndexError):
            raise HTTPException(400, "That plan can't be recorded.")
        count = 0
        with transaction(conn):
            for line in plan.lines:
                if line.account_id >= calculator.HOLDING_ID_OFFSET:
                    continue  # a fund inside a multi-fund account: its balance is typed per holding
                logic.apply_purchase(conn, line.account_id, line.units, line.amount, sell=line.action == "sell")
                count += 1
            audit(conn, user["name"], "plan_recorded", {"portfolio": group, "lines": count, "plan": plan_key(group, money)})
        return RedirectResponse(f"/accounts?g={group}&recorded={count}", status_code=303)

    @app.get("/accounts/goal/{key}", response_class=HTMLResponse)
    def accounts_goal_page(request: Request, key: str, user=Depends(current_user)):
        """Every fund in one bucket on one screen: units, money invested and target %
        side by side, saved together, with the totals underneath."""
        if key not in pm.GROUPS:
            raise HTTPException(404)
        accounts = {a["id"]: a for a in pm.group_accounts(conn, key)}
        funds = pm.group_funds(conn, key)
        total_value = sum(f.value for f in funds)
        rows = []
        for f in sorted(funds, key=lambda f: -f.value):
            acc = accounts.get(f.real_id) if f.kind == "account" else None
            rows.append({
                "fund": f, "acc": acc, "gl": gains.of(f.value, acc),
                "priced": bool(acc and acc["price_source"] in PRICE_FETCHERS and acc["symbol"]),
                "now_pct": f.value * 100 / total_value if total_value else 0,
            })
        target_sum = sum(f.target_pct or 0 for f in funds)
        return render(
            request, "accounts_goal.html", user, key=key, label=pm.GROUPS[key], rows=rows,
            total_value=total_value, target_sum=target_sum, total_gl=gains.total([(r["fund"].value, r["acc"]) for r in rows]),
            error=request.query_params.get("error"),
        )

    def enter_balance(user_name: str, balance: int, account_id: int | None = None, holding_id: int | None = None) -> None:
        """One balance typed on a fund's own page. It joins this month's session while that
        is open; once the month is approved and locked, it's recorded on its own."""
        session = logic.get_or_create_session(conn, logic.current_month())
        if session["status"] == "draft":
            return logic.save_balances(conn, session, {holding_id or account_id: balance}, user_name, holdings=bool(holding_id))
        if holding_id:
            account_id = conn.execute("SELECT account_id FROM holdings WHERE id = ?", (holding_id,)).fetchone()["account_id"]
        with transaction(conn):
            logic.record_balance(conn, account_id, balance, holding_id)
            audit(conn, user_name, "balance_saved", {"account": account_id})

    def other_targets(group: str | None, real_id: int, kind: str) -> float:
        """What the rest of the bucket's targets add up to, for the hint by the target box."""
        return round(sum(f.target_pct for f in pm.group_funds(conn, group)
                         if (f.kind, f.real_id) != (kind, real_id)), 2) if group else 0

    def seed_units(account_id: int, shares_val: float, user_name: str) -> None:
        """Units seed (or refresh) one snapshot, exactly as if the balance had been
        typed in, so a fund tracked by units never needs a balance typed."""
        acc = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
        fund_price = pm.market_price(conn, acc)
        if fund_price or shares_val == 0:
            computed = round(shares_val * fund_price) if fund_price else 0
            enter_balance(user_name, computed, account_id=account_id)
        with transaction(conn):
            gains.follow_units(conn, account_id)

    @app.post("/accounts/goal/{key}/funds")
    async def accounts_goal_save(request: Request, key: str, user=Depends(current_user)):
        if key not in pm.GROUPS:
            raise HTTPException(404)
        form = await request.form()
        changes, reseed = [], []
        for acc in pm.group_accounts(conn, key):
            i = acc["id"]
            if not any(f"{n}_{i}" in form for n in ("units", "invested", "target")):
                continue
            units, invested, target = (str(form.get(f"{n}_{i}", "")).strip() for n in ("units", "invested", "target"))
            try:
                units_val = logic.parse_number(units, logic.MAX_UNITS) if units else None
                invested_val = logic.parse_money(invested) if invested else acc["invested"]
                target_val = float(target) if target else 0.0 if f"target_{i}" in form else acc["target_pct"]
                if (units_val is not None and units_val < 0) or (invested_val is not None and invested_val < 0) \
                        or not 0 <= (target_val or 0) <= 100:
                    raise ValueError
            except ValueError:
                msg = f"Check the numbers for {acc['name']}: units and money are positive, target is 0 to 100."
                return RedirectResponse(f"/accounts/goal/{key}?{urlencode({'error': msg})}", status_code=303)
            priced = acc["price_source"] in PRICE_FETCHERS and acc["symbol"]
            if not priced or f"units_{i}" not in form:
                units_val = acc["shares"]  # units only apply to a fund with a market price
            changes.append((units_val, invested_val, target_val, i))
            if units_val is not None and units_val != acc["shares"]:
                reseed.append((i, units_val))
        with transaction(conn):
            conn.executemany("UPDATE accounts SET shares = ?, invested = ?, target_pct = ? WHERE id = ?", changes)
            audit(conn, user["name"], "funds_saved", {"group": key, "funds": len(changes)})
        for account_id, units_val in reseed:
            seed_units(account_id, units_val, user["name"])
        return RedirectResponse(f"/accounts/goal/{key}?saved=1", status_code=303)

    FUND_RANGES = {"1m": ("1M", 31), "1y": ("1Y", 365), "all": ("All", None)}

    @app.get("/accounts/{account_id}/edit", response_class=HTMLResponse)
    def account_edit_page(request: Request, account_id: int, user=Depends(current_user)):
        acc = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
        if not acc:
            raise HTTPException(404)
        group = pm.group_of(acc)
        value = estimates.current_values(conn).get(account_id, (None, False))[0]
        total = sum(f.value for f in pm.group_funds(conn, group)) if group else 0
        q = request.query_params
        # The fund's own chart: its price, with the purchases ticked off in sessions ringed on it.
        fund_range = q.get("range") if q.get("range") in FUND_RANGES else "1y"
        days = FUND_RANGES[fund_range][1]
        buys = gains.buys(conn, account_id)
        line = pm.price_line(conn, acc, (date.today() - timedelta(days=days)).isoformat() if days else None)
        price_chart = band_chart({"Price": line}, marks=tuple(b["date"] for b in buys)) if len(line) > 1 else None
        tax_row = next((r for r in tax.portfolio_tax(conn)["rows"] if r["account"]["id"] == account_id), None)
        # A fund left out of the total has no estimate: say why instead of ₪0.
        tax_why = tax_row["note"] if tax_row and (tax_row.get("cost_unknown") or tax_row.get("not_counted")) else None
        return render(request, "accounts_edit.html", user, tax_why=tax_why, acc=acc, verified=tax.VERIFIED_TAX_INDEX.get(acc["symbol"]), index=tax.index_used(acc),
                      buys=buys, price_chart=price_chart,
                      fund_ranges=FUND_RANGES, fund_range=fund_range, tax_est=tax_row["tax"] if tax_row and "tax" in tax_row and not tax_why else None, back=f"/accounts?g={group}" if group else "/retirement",
                      back_label=pm.GROUPS[group] if group else "Pension", balance_now=value,
                      share=(value or 0) * 100 / total if total else None, gl=(gains.of(value, acc) or gains.since_typed(value, estimates.all_estimates(conn).get(account_id))) if value else None,
                      price_day=gains.price_days(conn, [acc])[account_id],
                      priced=acc["price_source"] in PRICE_FETCHERS and bool(acc["symbol"]),
                      bucket="ira" if acc["portfolio"] == "ira" else acc["bucket"], bucket_names={**pm.GROUPS, **{
                          k: BUCKETS[k] for k in ("hishtalmut", "pension")}},
                      other_targets=other_targets(group, account_id, "account"), error=q.get("error"),
                      saved=q.get("saved"), nodate=q.get("nodate"), opened=q.get("field") if q.get("error") else None)

    @app.post("/accounts/{account_id}/set")
    def account_set(account_id: int, user=Depends(current_user), field: str = Form(...), value: str = Form(""),
                    back: str = Form("")):
        """One line of a fund's screen. Everything else is passed on as it is, so the same
        checks and follow-ups run as when a whole fund is saved."""
        acc = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
        if not acc:
            raise HTTPException(404)
        value = value.strip()
        if field == "tax_index":
            if value not in ("CPI", "USD", "EUR", "GBP", acc["currency"]) or value == "ILS":
                raise HTTPException(400, "Unknown tax index.")
            with transaction(conn):
                conn.execute("UPDATE accounts SET tax_method = ?, tax_currency = ? WHERE id = ?",
                             ("ils_cpi", "", account_id) if value == "CPI" else ("foreign_fx", value, account_id))
                audit(conn, user["name"], "account_saved", {"name": acc["name"], "tax_index": value})
            tax.fetch_purchase_rate(conn, account_id)
            return RedirectResponse(f"/accounts/{account_id}/edit?saved=1", status_code=303)
        amount = lambda agorot: f"{agorot / 100:.2f}" if agorot else ""
        now = dict(
            name=acc["name"], bucket="ira" if acc["portfolio"] == "ira" else acc["bucket"], institution=acc["institution"],
            owner=acc["owner"], track=acc["track"], active=str(acc["active"]), price_source=acc["price_source"],
            symbol=acc["symbol"], currency=acc["currency"], opened_on=acc["opened_on"] or "",
            target_pct=repr(acc["target_pct"] or 0), unit_price=amount(acc["unit_price"]),
            shares="" if acc["shares"] is None else logic.plain_number(acc["shares"]), invested=None, tax_method=acc["tax_method"],
            invested_date=acc["invested_date"] or "", invested_fx=amount(acc["invested_fx"]),
            exposure_market=acc["exposure_market"], exposure_currency=acc["exposure_currency"], balance="",
            exposure_index=acc["exposure_index"], monthly_deposit=None,
        )
        column = {"name": "name", "units": "shares", "balance": "balance", "bought": "invested_date", "opened": "opened_on",
                  "target": "target_pct", "bucket": "bucket", "active": "active", "held_at": "institution",
                  "holds": "exposure_index", "deposit": "monthly_deposit"}.get(field)
        if not column:
            raise HTTPException(400, "Unknown field.")
        page = f"/accounts/{account_id}/edit"
        if not value and field in ("name", "units", "balance", "bucket"):
            return RedirectResponse(f"{page}?{urlencode({'error': 'Type something to save.', 'field': field})}", status_code=303)
        now[column] = value
        try:
            done = account_save(user=user, id=account_id, return_to="/accounts", full_form="", **now)
        except HTTPException as exc:
            return RedirectResponse(f"{page}?{urlencode({'error': exc.detail, 'field': field})}", status_code=303)
        if field == "active" and value == "1" and not acc["active"]:
            before = logic.latest_entered(conn, account_id, nonzero=True)
            if before and not logic.latest_entered(conn, account_id):
                enter_balance(user["name"], before, account_id=account_id)
        if field == "holds":
            return RedirectResponse("/exposure", status_code=303)
        if field == "held_at" and back == "broker":
            return RedirectResponse("/accounts/broker/" + quote(value or "Other", safe=""), status_code=303)
        if field == "active" and value == "0":
            if logic.latest_entered(conn, account_id):
                enter_balance(user["name"], 0, account_id=account_id)  # the history ends here
            group = pm.group_of(acc)
            return RedirectResponse(f"/accounts?g={group}" if group else "/retirement", status_code=303)
        return RedirectResponse(f"{page}?{'nodate' if 'nodate' in done.headers['location'] else 'saved'}=1", status_code=303)

    @app.get("/accounts/holdings/{holding_id}/edit", response_class=HTMLResponse)
    def holding_edit_page(request: Request, holding_id: int, user=Depends(current_user)):
        h = conn.execute("SELECT h.*, a.name AS account_name FROM holdings h JOIN accounts a ON a.id = h.account_id "
                         "WHERE h.id = ?", (holding_id,)).fetchone()
        if not h:
            raise HTTPException(404)
        group = pm.group_of(conn.execute("SELECT * FROM accounts WHERE id = ?", (h["account_id"],)).fetchone())
        return render(request, "holding_edit.html", user, h=h, back=f"/accounts?g={group}" if group else "/retirement",
                      back_label=pm.GROUPS[group] if group else "Pension",
                      balance_now=estimates.holding_current_values(conn).get(holding_id, (None, False))[0],
                      other_targets=other_targets(group, holding_id, "holding"),
                      error=request.query_params.get("error"), saved=request.query_params.get("saved"))

    @app.post("/accounts/holdings/{holding_id}")
    def holding_save(holding_id: int, user=Depends(current_user), name: str = Form(""), balance: str = Form(""),
                     target_pct: str | None = Form(None), full_form: str = Form("")):
        """A fund inside a multi-fund account: its name, target and today's balance."""
        h = conn.execute("SELECT * FROM holdings WHERE id = ?", (holding_id,)).fetchone()
        if not h:
            raise HTTPException(404)
        try:
            amount = logic.parse_money(balance) if balance.strip() else None
            if amount is not None and amount < 0:
                raise ValueError("The balance can't be negative.")
            if not name.strip():
                raise ValueError("Give the fund a name.")
            target = h["target_pct"]
            if full_form:
                target_pct = target_pct or ""
            if target_pct is not None:
                try:
                    target = float(target_pct) if target_pct.strip() else 0.0
                except ValueError:
                    target = -1
                if not 0 <= target <= 100:
                    raise ValueError("The target is a number from 0 to 100.")
        except ValueError as exc:
            return RedirectResponse(f"/accounts/holdings/{holding_id}/edit?{_err(exc)}", status_code=303)
        if (name.strip(), target) != (h["name"], h["target_pct"]):
            with transaction(conn):
                conn.execute("UPDATE holdings SET name = ?, target_pct = ? WHERE id = ?", (name.strip(), target, holding_id))
                audit(conn, user["name"], "holding_saved", {"holding": holding_id})
        if amount is not None:
            enter_balance(user["name"], amount, holding_id=holding_id)
        return RedirectResponse(f"/accounts/holdings/{holding_id}/edit?saved=1", status_code=303)

    @app.get("/accounts/broker/{institution}", response_class=HTMLResponse)
    def accounts_broker_page(request: Request, institution: str, user=Depends(current_user)):
        accounts = pm.broker_accounts(conn, institution)
        funds = pm.broker_funds(conn, institution)
        chart = pie_chart([(f.name, f.symbol, f.value) for f in funds])
        by_id = {a["id"]: a for a in accounts}
        fund_rows, total_value, total_invested = [], 0, 0
        for f in funds:
            acc = by_id.get(f.real_id) if f.kind == "account" else None
            fund_invested = acc["invested"] if acc else None
            fund_rows.append({"fund": f, "acc": acc, "gl": gains.of(f.value, acc)})
            total_value += f.value
            total_invested += 0 if acc and estimates.untyped(f.value, acc) else fund_invested or 0
        return render(
            request, "accounts_broker.html", user, institution=institution, accounts=accounts,
            brokers=sorted({r["institution"] for r in conn.execute("SELECT DISTINCT institution FROM accounts WHERE institution != ''")}),
            fund_rows=fund_rows, chart=chart, total_value=total_value, total_invested=total_invested,
            total_gl=gains.total([(r["fund"].value, r["acc"]) for r in fund_rows]),
        )

    SAFE_REDIRECTS = {"/accounts", "/retirement", *[f"/accounts/goal/{k}" for k in pm.GROUPS],
                      *[f"/accounts?g={k}" for k in pm.GROUPS]}

    @app.get("/accounts/add", response_class=HTMLResponse)
    def account_add_page(request: Request, user=Depends(current_user)):
        group, held_at = request.query_params.get("g"), request.query_params.get("held_at", "")[:60]
        if group in ("hishtalmut", "pension"):  # chosen on the form: the two share one page
            return render(request, "accounts_add.html", user, held_at=held_at, group=None, default_bucket=group,
                          back_label="Pension + Hishtalmut", return_to="/retirement")
        group = group if group in pm.GROUPS else None
        return render(request, "accounts_add.html", user, held_at=held_at, group=group,
                      return_to=f"/accounts?g={group}" if group else "/accounts")

    @app.get("/funds/lookup")
    def fund_lookup(q: str = "", bucket: str = "", user=Depends(current_user)):
        return JSONResponse(lookup.lookup(conn, q[:40], bucket))

    fund_list_failed = [-1e9]  # when the last first-time fetch failed (time.monotonic)

    track_list_failed = [-1e9]
    track_list_fetching = [False]

    async def fetch_first_tracks(empty: list[str]) -> None:
        got = {}

        def fetch():  # off the event loop, so it must not touch the database
            with sources.limited(sources.Budget(timeout=8, total=20)):
                for source in empty:
                    try:
                        got[source] = sources.fetch_tracks(source)
                    except Exception as exc:  # the number can still be typed
                        print(f"track list: {exc}", file=sys.stderr)

        # Let other requests in while data.gov.il answers, as the broker upload does.
        track_list_fetching[0] = True
        one_at_a_time.release()
        try:
            await run_in_threadpool(fetch)
        finally:
            track_list_fetching[0] = False
            await one_at_a_time.acquire()
        for source in empty:
            if not track_list.refresh(conn, source, got.get(source, [])):
                track_list_failed[0] = time.monotonic()

    @app.get("/funds/search")
    async def fund_search(q: str = "", bucket: str = "", user=Depends(current_user)):
        if bucket in ("pension", "hishtalmut"):
            empty = [s for s in track_list.SOURCES if not conn.execute(
                "SELECT 1 FROM fund_tracks WHERE source = ? LIMIT 1", (s,)).fetchone()]
            # the phone's daily job brings both lists; a tap never waits for them there
            if empty and not db.local_mode() and not track_list_fetching[0] and time.monotonic() - track_list_failed[0] >= 900:
                await fetch_first_tracks(empty)
            found = track_list.search(conn, q, bucket)
            lang = i18n.lang_of(user)
            for f in found:
                f["returns"] = i18n.t("No track data", lang) if f["r12"] is f["r36"] is f["r60"] is None else i18n.t(
                    "Past returns: 12 months {a} · 3 years total {b} · 5 years total {c} · {month}", lang,
                    a=logic.fmt_pct(f["r12"]), b=logic.fmt_pct(f["r36"]), c=logic.fmt_pct(f["r60"]),
                    month=i18n.tr(logic.fmt_month_label(f["period"]), lang))
            return JSONResponse(found)
        if not db.local_mode() and not conn.execute("SELECT 1 FROM fund_list LIMIT 1").fetchone():
            if time.monotonic() - fund_list_failed[0] < 900:  # TASE was down a moment ago
                return JSONResponse([])
            try:
                await run_in_threadpool(funds_list.refresh, conn)
            except Exception as exc:  # the form still works by hand
                fund_list_failed[0] = time.monotonic()
                print(f"fund list: {exc}", file=sys.stderr)
                return JSONResponse([])
        return JSONResponse(funds_list.search(conn, q))

    @app.get("/accounts/add-several", response_class=HTMLResponse)
    def account_add_several_page(request: Request, user=Depends(current_user)):
        group = request.query_params.get("g")
        group = group if group in pm.GROUPS else "long_term"
        return render(request, "accounts_add_several.html", user, group=group, rows=range(6),
                      error=request.query_params.get("error"))

    @app.post("/accounts/add-several")
    async def account_add_several(request: Request, user=Depends(current_user)):
        """Several funds of one bucket at once: number or ticker, units, invested and target
        per row. Each row is saved exactly like the one-fund form, lookup included."""
        # Lookups wait on other sites, so everything after the form runs off the event loop.
        return await run_in_threadpool(add_several, await request.form(), user)

    def add_several(form, user):
        group = str(form.get("bucket", ""))
        if group not in pm.GROUPS:
            raise HTTPException(400, "Unknown bucket.")
        added, problems = 0, []
        for i in range(50):
            symbol = str(form.get(f"symbol_{i}", "")).strip()
            name = str(form.get(f"name_{i}", "")).strip()
            if not symbol and not name:
                continue
            units = str(form.get(f"units_{i}", "")).strip()
            found = lookup.lookup(conn, symbol, group) if symbol else {"found": False}
            source = found["price_source"] if found["found"] else (lookup.infer_source(symbol, group) if symbol else "")
            if units and source not in PRICE_FETCHERS:
                problems.append(f"{symbol or name} has no daily price, so units can't value it. "
                                "Add it with Add a fund and type its balance instead.")
                continue
            try:
                new_account(
                    user, name=name or found.get("name", ""), bucket=group, institution=found.get("institution", ""),
                    price_source=source, symbol=found.get("symbol", symbol), currency=found.get("currency", "ILS"),
                    target_pct=str(form.get(f"target_{i}", "")), shares=units, invested=str(form.get(f"invested_{i}", "")),
                    invested_date=str(form.get(f"bought_{i}", "")), exposure_market=found.get("exposure_market", ""),
                    exposure_currency=found.get("exposure_currency", ""),
                )
                added += 1
            except HTTPException as exc:
                problems.append(f"{symbol or name}: {exc.detail}")
        if problems:
            msg = f"Added {added}. " + " ".join(problems)
            return RedirectResponse(f"/accounts/add-several?g={group}&{urlencode({'error': msg})}", status_code=303)
        return RedirectResponse(f"/accounts/goal/{group}?saved=1" if added else f"/accounts?g={group}", status_code=303)

    @app.post("/accounts")
    def account_save(
        user=Depends(current_user),
        id: int | None = Form(None), name: str = Form(""), bucket: str = Form(...),
        institution: str = Form(""), owner: str = Form("joint"), track: str = Form(""),
        active: str = Form("1"), price_source: str = Form(""), symbol: str = Form(""),
        currency: str = Form("ILS"), opened_on: str = Form(""), target_pct: str | None = Form(None), unit_price: str = Form(""),
        shares: str = Form(""), invested: str | None = Form(None), return_to: str = Form(""),
        tax_method: str = Form(""), invested_date: str = Form(""), invested_fx: str = Form(""),
        exposure_market: str = Form(""), exposure_currency: str = Form(""), balance: str = Form(""),
        exposure_index: str | None = Form(None), full_form: str = Form(""),
        monthly_deposit: str | None = Form(None),
    ):
        # An emptied field arrives as None, just like one the form doesn't have. The fund's
        # own form says it has them all, so there empty means cleared.
        if full_form:
            target_pct, exposure_index = target_pct or "", exposure_index or ""
        # "IRA" is offered as a bucket choice, but internally it's long-term money
        # tagged with portfolio='ira' (BUCKETS has no separate IRA bucket).
        portfolio = "ira" if bucket == "ira" else ""
        if bucket == "ira":
            bucket = "long_term"
        # Added by number or ticker alone (no script, or the lookup wasn't run): look it
        # up now to fill in what was left blank, or at least infer the price source.
        if symbol.strip() and not price_source:
            found = lookup.lookup(conn, symbol, bucket)
            if found["found"]:
                price_source, symbol = found["price_source"], found["symbol"]
                name = name.strip() or found["name"]
                institution = institution.strip() or found.get("institution", "")
                if currency.strip().upper() in ("", "ILS"):
                    currency = found["currency"]
                exposure_market = exposure_market or found["exposure_market"]
                exposure_currency = exposure_currency or found["exposure_currency"]
            else:
                price_source = lookup.infer_source(symbol, bucket)
        if not name.strip():
            name = symbol.strip().upper()
        if bucket not in BUCKETS or not name.strip():
            raise HTTPException(400, "Name and a valid bucket are required.")
        if price_source not in PRICE_SOURCES:
            raise HTTPException(400, "Unknown price source.")
        if price_source in DIGIT_SYMBOL_SOURCES and symbol.strip() and not symbol.strip().isdigit():
            raise HTTPException(400, "Gemel-Net and Pensia-Net fund numbers are digits only.")
        try:
            if target_pct is None and id:  # a form without the field keeps the target
                existing = conn.execute("SELECT target_pct FROM accounts WHERE id = ?", (id,)).fetchone()
                target = existing["target_pct"] if existing else 0.0
            else:
                target = float(target_pct) if (target_pct or "").strip() else 0.0
            price = logic.parse_money(unit_price) if unit_price.strip() else None
            if not 0 <= target <= 100 or (price is not None and price <= 0):
                raise ValueError
        except ValueError:
            raise HTTPException(400, "Target % is 0 to 100 and the unit price is a positive number.")
        try:
            shares_val = logic.parse_number(shares, logic.MAX_UNITS) if shares.strip() else None
            if invested is None and id:  # no form asks for it any more; what was typed once is kept
                kept = conn.execute("SELECT invested FROM accounts WHERE id = ?", (id,)).fetchone()
                invested_val = kept["invested"] if kept else None
            else:
                invested_val = logic.parse_money(invested) if (invested or "").strip() else None
            balance_val = logic.parse_money(balance) if balance.strip() else None
            if balance_val is not None and balance_val < 0:
                raise ValueError
            if shares_val is not None and shares_val < 0:
                raise ValueError
            deposit_val = logic.parse_money(monthly_deposit) if (monthly_deposit or "").strip() else None
            if deposit_val is not None and deposit_val < 0:
                raise ValueError
        except ValueError:
            raise HTTPException(400, "Type a number such as 1,250 or 12.50.")
        if shares_val is not None and (price_source not in PRICE_FETCHERS or not symbol.strip()):
            raise HTTPException(400, "Units only apply to a fund with a market price (a ticker or TASE number).")
        if tax_method not in ("", "ils_cpi", "foreign_fx"):
            raise HTTPException(400, "Unknown tax method.")
        if exposure_market and exposure_market not in exposure.EXPOSURE_MARKETS:
            raise HTTPException(400, "Unknown exposure market.")
        if exposure_currency and exposure_currency not in ("USD", "ILS", "EUR", "GBP", "other"):
            raise HTTPException(400, "Unknown exposure currency.")
        if exposure_index and exposure_index not in makeup.PROFILES:
            raise HTTPException(400, "Unknown index.")
        try:
            invested_date_val = invested_date.strip() or None
            if invested_date_val:
                if not "1990-01-01" <= datetime.strptime(invested_date_val, "%Y-%m-%d").date().isoformat() <= date.today().isoformat():
                    raise ValueError
            invested_fx_val = round(float(invested_fx) * 100) if invested_fx.strip() else None
            if invested_fx_val is not None and invested_fx_val < 0:
                raise ValueError
        except ValueError:
            raise HTTPException(400, "The purchase date can't be in the future, and its cost must be a positive number.")
        try:
            opened = logic.parse_date(opened_on, latest=date.today())
        except ValueError:
            raise HTTPException(400, "Check the opening date: it can't be in the future.")
        fields = (name.strip(), bucket, institution.strip(), owner.strip(), track.strip(),
                  price_source, symbol.strip().upper(), estimates.in_major_units(currency.strip() or "ILS", 0)[0], opened,
                  portfolio, target, price, shares_val, invested_val, tax_method, invested_date_val, invested_fx_val,
                  exposure_market, exposure_currency)
        with transaction(conn):
            old = conn.execute("SELECT * FROM accounts WHERE id = ?", (id,)).fetchone() if id else None
            if id:
                conn.execute(
                    "UPDATE accounts SET name=?, bucket=?, institution=?, owner=?, track=?, price_source=?, symbol=?, "
                    "currency=?, opened_on=?, portfolio=?, target_pct=?, unit_price=?, shares=?, invested=?, "
                    "tax_method=?, invested_date=?, invested_fx=?, exposure_market=?, exposure_currency=?, "
                    "active=? WHERE id=?",
                    (*fields, 1 if active == "1" else 0, id),
                )
                account_id = id
            else:
                cur = conn.execute(
                    "INSERT INTO accounts (id, name, bucket, institution, owner, track, price_source, symbol, currency, "
                    "opened_on, portfolio, target_pct, unit_price, shares, invested, tax_method, invested_date, "
                    "invested_fx, exposure_market, exposure_currency) "
                    "VALUES (new_id(), ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    fields,
                )
                account_id = cur.lastrowid
            if exposure_index is not None:  # not every form that saves a fund has this field
                conn.execute("UPDATE accounts SET exposure_index = ? WHERE id = ?", (exposure_index, account_id))
            # None means a form without the field, which keeps it; empty clears it.
            saved_deposit = monthly_deposit is not None and bucket in ("pension", "hishtalmut")
            if saved_deposit:
                conn.execute("UPDATE accounts SET monthly_deposit = ? WHERE id = ?", (deposit_val, account_id))
            same_fund = old and (old["price_source"], old["symbol"]) == (price_source, symbol.strip().upper())
            if old and not same_fund:
                gains.restart(conn, account_id)
            if same_fund and old["name"] != name.strip() and not old["exposure_index"]:
                # A name of your own says nothing about what's inside, so keep what the old one told us.
                known = makeup.profile_key(old)
                renamed = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
                if known and not renamed["exposure_index"] and makeup.profile_key(renamed) != known:
                    conn.execute("UPDATE accounts SET exposure_index = ? WHERE id = ?", (known, account_id))
            audit(conn, user["name"], "account_saved", {"name": name.strip(), "bucket": bucket,
                                                        **({"monthly_deposit": deposit_val} if saved_deposit else {})})
        # Shares seed (or refresh) one snapshot automatically, exactly as if the balance
        # had been typed in - this is what lets a shares-tracked fund skip the manual
        # typing balances entirely from here on. A separate top-level
        # transaction: save_balances() opens its own.
        if shares_val is not None:
            if not (same_fund and old["shares"] == shares_val):  # a new name alone is not a new balance
                seed_units(account_id, shares_val, user["name"])
        elif balance_val is not None:  # a fund without units: today's balance
            enter_balance(user["name"], balance_val, account_id=account_id)
        # Profit or loss from the purchase date, at that day's price.
        no_price = False
        if shares_val and not (same_fund and (old["invested_date"], old["shares"]) == (invested_date_val, shares_val)):
            acc = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
            bought_at = gains.unit_price_on(conn, acc, invested_date_val) if invested_date_val else None
            no_price = bool(invested_date_val and not bought_at)
            rate = gains.rate_on(conn, acc, invested_date_val) if bought_at else None
            with transaction(conn):
                if bought_at:
                    gains.count_from(conn, account_id, invested_date_val, bought_at, rate)
                elif old and old["invested_date"] and acc["tracked_since"] == old["invested_date"]:
                    gains.count_from_entry(conn, account_id)
        if not old or old["invested_date"] != invested_date_val:
            tax.fetch_purchase_rate(conn, account_id)
        dest = return_to if (return_to in SAFE_REDIRECTS or return_to.startswith("/accounts/broker/")) else "/accounts"
        if no_price and dest.startswith("/accounts") and "/accounts/" not in dest:
            dest += ("&" if "?" in dest else "?") + "nodate=1"
        return RedirectResponse(dest, status_code=303)

    def new_account(user, **fields) -> None:
        """account_save for code that adds a fund: every field it doesn't give is blank."""
        blank = dict.fromkeys(("institution", "track", "price_source", "symbol", "opened_on", "target_pct", "unit_price", "shares",
                               "invested", "return_to", "tax_method", "invested_date", "invested_fx", "exposure_market",
                               "exposure_currency", "balance", "full_form", "monthly_deposit"), "")
        account_save(**{**blank, "user": user, "id": None, "owner": "joint", "active": "1", "currency": "ILS",
                        "exposure_index": None, **fields})

    @app.get("/goals", response_class=HTMLResponse)
    def goals_page(request: Request, user=Depends(current_user)):
        return goals_view(request, user)

    # How bad each status is, to tell whether saving a goal would set another one back.
    goal_rank = {"reached": 0, "on_track": 1, "starting": 1, "no_date": 1, "no_amount": 0,
                 "behind": 2, "unreachable": 3, "past_due": 3}

    def goals_view(request: Request, user, **extra):
        rows = conn.execute("SELECT * FROM goals ORDER BY active DESC, bucket, target_date").fetchall()
        plans = planner.goal_plans(conn)
        pace = {b: planner.recent_monthly(conn, b) for b in {p.goal["bucket"] for p in plans}}
        fire_goal = planner.fire_goal(conn)
        income_text, fire, fire_error = request.query_params.get("income", "").strip(), None, None
        if income_text:
            try:
                income = logic.parse_money(income_text)
                if not 0 < income <= 1_000_000_00:
                    raise ValueError
                fire = planner.fire_plan(conn, income)
            except ValueError:
                fire_error = "Type the monthly income in shekels, like 15,000."
        elif fire_goal and fire_goal["target_amount"]:  # what the present goal would pay
            income_text = f"{round(fire_goal['target_amount'] / planner.RULE_OF_300 / 100):,}"
        return render(request, "goals.html", user, fire_rate="%g" % (planner.FIRE_REAL_RETURN * 100), goals=rows, plans=plans, pace=pace, fire=fire, fire_goal=fire_goal,
                      income_text=income_text, fire_error=fire_error, fire_saved=request.query_params.get("fire_saved"),
                      error=request.query_params.get("error"), **extra)

    @app.post("/goals/fire")
    def fire_save(user=Depends(current_user), income: str = Form(...)):
        """Make the calculated amount the early-retirement goal, keeping its name and date."""
        try:
            amount = logic.parse_money(income)
            if not 0 < amount <= 1_000_000_00:
                raise ValueError
        except ValueError:
            return RedirectResponse(f"/goals?{urlencode({'income': income})}#early-retirement", status_code=303)
        goal, target = planner.fire_goal(conn), amount * planner.RULE_OF_300
        with transaction(conn):
            if goal:
                conn.execute("UPDATE goals SET target_amount = ? WHERE id = ?", (target, goal["id"]))
            else:
                conn.execute("INSERT INTO goals (id, name, bucket, target_amount) VALUES (new_id(), 'FIRE', 'long_term', ?)", (target,))
            audit(conn, user["name"], "goal_saved", {"name": goal["name"] if goal else "FIRE", "bucket": "long_term"})
        return RedirectResponse(f"/goals?{urlencode({'income': income, 'fire_saved': 1})}#early-retirement", status_code=303)

    @app.post("/goals")
    def goal_save(
        request: Request, user=Depends(current_user),
        id: int | None = Form(None), name: str = Form(...), bucket: str = Form(...),
        target_amount: str = Form(...), target_date: str = Form(""), active: str = Form("1"),
        confirm: str = Form(""),
    ):
        if bucket not in BUCKETS or not name.strip():
            raise HTTPException(400, "Name and a valid bucket are required.")
        try:
            amount = logic.parse_money(target_amount)
        except ValueError:
            raise HTTPException(400, "Target: type an amount such as 80,000.")
        try:
            due = logic.parse_date(target_date)
        except ValueError:
            msg = f"{name.strip()} wasn't saved: check the target date, including the year."
            return RedirectResponse(f"/goals?{urlencode({'error': msg})}", status_code=303)
        with transaction(conn):
            before = {p.goal["id"]: p for p in planner.goal_plans(conn)}
            if id:
                conn.execute(
                    "UPDATE goals SET name=?, bucket=?, target_amount=?, target_date=?, active=? WHERE id=?",
                    (name.strip(), bucket, amount, due, 1 if active == "1" else 0, id),
                )
            else:
                conn.execute(
                    "INSERT INTO goals (id, name, bucket, target_amount, target_date) VALUES (new_id(), ?, ?, ?, ?)",
                    (name.strip(), bucket, amount, due),
                )
            hits = [{"name": before[p.goal["id"]].goal["name"], "status": p.status,
                     "moved": max(0, before[p.goal["id"]].funded - p.funded)}
                    for p in planner.goal_plans(conn)
                    if p.goal["id"] != id and p.goal["id"] in before
                    and goal_rank[p.status] > goal_rank[before[p.goal["id"]].status]]
            if hits and confirm != "1":
                conn.rollback()  # nothing is saved until "Save anyway"
            else:
                audit(conn, user["name"], "goal_saved", {"name": name.strip(), "bucket": bucket})
                hits = []
        if hits:
            goal = {"id": id, "name": name.strip(), "bucket": bucket, "target_amount": amount,
                    "target_date": due, "active": active == "1"}
            return goals_view(request, user, pending=goal, hits=hits)
        return RedirectResponse("/goals", status_code=303)

    setup.add_routes(app, conn, current_user, render, new_account)
    brokers.add_routes(app, conn, current_user, render)

    # ---- dynamic investment calculator ----------------------------------------

    @app.get("/calculator", response_class=HTMLResponse)
    def calculator_page(request: Request, portfolio: str = "long_term", amount: str = "",
                        user=Depends(current_user)):
        chosen = portfolio if portfolio in calculator.PORTFOLIOS else "long_term"
        result, recorded = None, 0
        if amount.strip():
            try:
                money = logic.parse_money(amount)
            except ValueError:
                raise HTTPException(400, "Please enter an amount in shekels.")
            result, recorded = pm.calculate(conn, chosen, money), recorded_today(chosen, money)
        return render(
            request, "calculator.html", user, chosen=chosen, amount_text=amount, result=result, recorded=recorded,
            drift={k: pm.drift(conn, k) for k in calculator.PORTFOLIOS},
            rules=pm.settings(conn),
        )

    @app.post("/calculator/settings")
    def calculator_settings(user=Depends(current_user), band_pct: str = Form("10"), fee: str = Form("0"),
                            min_trade: str = Form("0"), reserve: str = Form("0")):
        try:
            band = float(band_pct)
            fee_a, min_a, reserve_a = logic.parse_money(fee or "0"), logic.parse_money(min_trade or "0"), logic.parse_money(reserve or "0")
            if not 0 <= band <= 100 or fee_a < 0 or min_a < 0 or reserve_a < 0:
                raise ValueError
        except ValueError:
            raise HTTPException(400, "Please enter numbers.")
        with transaction(conn):
            db.set_setting(conn, "calc_band_pct", f"{band:g}")
            db.set_setting(conn, "calc_fee", str(fee_a))
            db.set_setting(conn, "calc_min_trade", str(min_a))
            db.set_setting(conn, "calc_reserve", str(reserve_a))
            audit(conn, user["name"], "calculator_rules_saved")
        return RedirectResponse("/calculator", status_code=303)

    def passkey_fresh(request: Request) -> bool:
        # A session made without a passkey (a sign-in bypass) also looks fresh.
        return auth.fresh_sign_in(request) and auth.current_passkey(request) is not None

    @app.get("/settings", response_class=HTMLResponse)
    def settings_page(request: Request, user=Depends(current_user)):
        values = {k: db.get_setting(conn, k) for k in db.DEFAULT_SETTINGS}
        year = date.today().year
        people = [(u["id"], u["name"], db.get_setting(conn, tax.other_income_key(year, u["id"])))
                  for u in conn.execute("SELECT id, name FROM users ORDER BY id")]
        return render(request, "settings.html", user, values=values, people=people, year=year,
                      last_backup=backup.last_good(conn)[:10], fresh=passkey_fresh(request))

    def send_export(request: Request, user, kind: str, suffix: str, build):
        if not passkey_fresh(request):
            return RedirectResponse("/settings#backups", status_code=303)  # the card asks to sign in again
        handle, path = tempfile.mkstemp(suffix=f".{suffix}")
        os.close(handle)
        try:
            build(conn, path)
            with transaction(conn):
                audit(conn, user["name"], "data_exported", {"format": kind})
        except BaseException as exc:
            os.unlink(path)
            if isinstance(exc, (OSError, sqlite3.Error, backup.BackupError)):
                print(f"export failed: {type(exc).__name__}", file=sys.stderr)
                raise HTTPException(503, "The file couldn't be made. Nothing was changed. Try again.") from exc
            raise
        return FileResponse(path, filename=f"alloc-{db.now()[:10]}.{suffix}", background=BackgroundTask(os.unlink, path))

    @app.post("/settings/export/csv")
    def export_csv(request: Request, user=Depends(current_user)):
        return send_export(request, user, "csv", "zip", backup.export_zip)

    @app.post("/settings/export/db")
    def export_db(request: Request, user=Depends(current_user)):
        return send_export(request, user, "database", "db", backup.copy)

    # ---- RiseUp --------------------------------------------------------------

    def riseup_cushion() -> int:
        """Agorot: the household's own safety cushion, or a month of living expenses."""
        return int(db.get_setting(conn, "riseup_cushion") or db.get_setting(conn, "monthly_expenses"))

    def riseup_back(query: str = ""):
        return RedirectResponse(f"/settings/riseup{query}", status_code=303)

    @app.get("/settings/riseup", response_class=HTMLResponse)
    def riseup_page(request: Request, user=Depends(current_user)):
        row = conn.execute("SELECT connected_by, connected_at FROM riseup_connection").fetchone()
        error = request.query_params.get("error")
        try:
            riseup.load(conn, app.state.secret_key)
        except riseup.RiseUpError as exc:
            error = str(exc)
        own = db.get_setting(conn, "riseup_cushion")
        return render(
            request, "riseup.html", user, connected=row,
            expires=(date.fromisoformat(row["connected_at"][:10]) + timedelta(days=riseup.TOKEN_DAYS)).isoformat() if row else None,
            fresh=passkey_fresh(request), error=error,
            note=riseup.CODE_WORKS.get(request.query_params.get("note")),
            cushion_text=(logic.fmt_money_input(int(own)) or "0") if own else "",
            monthly_expenses=int(db.get_setting(conn, "monthly_expenses")),
        )

    @app.post("/settings/riseup/connect")
    def riseup_connect(request: Request, user=Depends(current_user), token: str = Form("")):
        if not passkey_fresh(request):
            return riseup_back()  # the page asks to sign in again
        token = token.strip()
        if not re.fullmatch(riseup.TOKEN_RULE, token):
            return riseup_back(f"?{_err(ValueError('This is not a RiseUp code. A code starts with riseup_pat_.'))}")
        note, today = "", riseup.today()
        try:
            riseup.suggest(*riseup.read(token, today), today, 0)
        except riseup.RiseUpError as exc:
            works = next((key for key, message in riseup.CODE_WORKS.items() if message == str(exc)), None)
            if not works:
                return riseup_back(f"?{_err(exc)}")
            note = f"?note={works}"
        with transaction(conn):
            riseup.save(conn, app.state.secret_key, token, user["name"])
            audit(conn, user["name"], "riseup_connected")
        return riseup_back(note)

    @app.post("/settings/riseup/disconnect")
    def riseup_disconnect(user=Depends(current_user)):
        with transaction(conn):
            riseup.delete(conn)
            audit(conn, user["name"], "riseup_disconnected")
        return riseup_back()

    @app.post("/settings/riseup/cushion")
    def riseup_cushion_save(user=Depends(current_user), cushion: str = Form("")):
        try:
            value = str(logic.parse_money(cushion)) if cushion.strip() else ""
        except ValueError as exc:
            return riseup_back(f"?{_err(exc)}")
        with transaction(conn):
            db.set_setting(conn, "riseup_cushion", value)
            audit(conn, user["name"], "riseup_cushion_saved")
        return riseup_back()

    # ---- passkeys ------------------------------------------------------------

    def passkey_notices(user) -> dict:
        """The days a recovery link was made for this person and a passkey was added, until dismissed."""
        return {"notice": db.get_setting(conn, f"recovery_notice:{user['id']}"),
                "added_notice": db.get_setting(conn, f"passkey_added_notice:{user['id']}")}

    def sign_in_again():
        return RedirectResponse("/passkeys?reauth=1", status_code=303)

    def own_passkey(user, passkey_id: int):
        row = conn.execute("SELECT * FROM credentials WHERE id = ? AND user_id = ?", (passkey_id, user["id"])).fetchone()
        if not row:
            raise HTTPException(404, "There is nothing at this address.")
        return row

    @app.get("/passkeys", response_class=HTMLResponse)
    def passkeys_page(request: Request, user=Depends(current_user)):
        return render(
            request, "passkeys.html", user,
            passkeys=conn.execute("SELECT * FROM credentials WHERE user_id = ? ORDER BY id", (user["id"],)).fetchall(),
            current=auth.current_passkey(request),
            others=conn.execute("SELECT * FROM users WHERE id != ? ORDER BY id", (user["id"],)).fetchall(),
            can_invite=conn.execute("SELECT COUNT(*) c FROM users").fetchone()["c"] < auth.MAX_USERS,
            **passkey_notices(user),
            reauth=request.query_params.get("reauth"),
            made=request.session.pop("invite_link", None),  # shown once, never in a URL
            error=request.query_params.get("error"),
        )

    @app.post("/passkeys/{passkey_id}/label")
    def passkey_rename(passkey_id: int, user=Depends(current_user), label: str = Form("")):
        own_passkey(user, passkey_id)
        with transaction(conn):
            conn.execute("UPDATE credentials SET label = ? WHERE id = ?", (label.strip()[:60], passkey_id))
            audit(conn, user["name"], "passkey_renamed")
        return RedirectResponse("/passkeys", status_code=303)

    @app.post("/passkeys/{passkey_id}/remove")
    def passkey_remove(request: Request, passkey_id: int, user=Depends(current_user)):
        own_passkey(user, passkey_id)
        if not auth.fresh_sign_in(request):
            return sign_in_again()
        if conn.execute("SELECT COUNT(*) c FROM credentials WHERE user_id = ?", (user["id"],)).fetchone()["c"] < 2:
            return RedirectResponse(f"/passkeys?{_err(ValueError('Add another first.'))}", status_code=303)
        current = auth.current_passkey(request)
        with transaction(conn):
            # A sign-in from before passkeys were recorded may be the lost device's, so it ends too.
            conn.execute("DELETE FROM login_sessions WHERE user_id = ? AND (credential_id = ? OR credential_id IS NULL)",
                         (user["id"], passkey_id))
            # Nor may a link the lost device made (for its owner or the other member) outlive it.
            conn.execute("UPDATE invites SET used = 1 WHERE used = 0")
            conn.execute("DELETE FROM credentials WHERE id = ?", (passkey_id,))
            audit(conn, user["name"], "passkey_removed")
        if current in (passkey_id, None):
            request.session.clear()
            return RedirectResponse("/login", status_code=303)
        return RedirectResponse("/passkeys", status_code=303)

    def show_link(request: Request, name: str, hours: float):
        code = auth.create_invite(conn, name, hours)
        request.session["invite_link"] = {"name": name, "url": f"{auth.origin()}/register?code={code}"}

    # shortcut: link only, add a QR when a dependency-free encoder is worth it
    @app.post("/passkeys/add")
    def passkey_add_link(request: Request, user=Depends(current_user)):
        if not auth.fresh_sign_in(request):
            return sign_in_again()
        show_link(request, user["name"], 0.25)
        with transaction(conn):
            audit(conn, user["name"], "device_link_created")
        return RedirectResponse("/passkeys", status_code=303)

    @app.post("/passkeys/invite")
    def passkey_partner_invite(request: Request, user=Depends(current_user), name: str = Form("")):
        if not auth.fresh_sign_in(request):
            return sign_in_again()
        name = " ".join(name.split())
        taken = [r["name"].casefold() for r in conn.execute("SELECT name FROM users")]
        # An existing name would add a passkey to that person's account instead.
        if not 0 < len(name) <= 40 or name.casefold() in taken:
            return RedirectResponse(f"/passkeys?{_err(ValueError('Type a name that is not already used.'))}", status_code=303)
        if len(taken) >= auth.MAX_USERS:
            return RedirectResponse("/passkeys", status_code=303)
        with transaction(conn):
            # Only the newest invitation works, so a mistyped one can't be used later.
            conn.execute("UPDATE invites SET used = 1 WHERE used = 0 AND user_name NOT IN (SELECT name FROM users)")
            audit(conn, user["name"], "partner_invited", {"user": name})
        show_link(request, name, 24)
        return RedirectResponse("/passkeys", status_code=303)

    @app.post("/passkeys/recover/{member_id}")
    def passkey_recovery_link(request: Request, member_id: int, user=Depends(current_user)):
        if not auth.fresh_sign_in(request):
            return sign_in_again()
        member = conn.execute("SELECT * FROM users WHERE id = ? AND id != ?", (member_id, user["id"])).fetchone()
        if not member:
            raise HTTPException(404, "There is nothing at this address.")
        show_link(request, member["name"], 24)
        with transaction(conn):
            db.set_setting(conn, f"recovery_notice:{member_id}", db.now()[:10])
            audit(conn, user["name"], "recovery_link_created")
        alerts.ping("A recovery link was created")
        return RedirectResponse("/passkeys", status_code=303)

    @app.post("/passkeys/reauth")
    def passkey_reauth(request: Request, user=Depends(current_user)):
        with transaction(conn):
            conn.execute("DELETE FROM login_sessions WHERE token_hash = ?",
                         (hashlib.sha256((request.session.get("sid") or "").encode()).hexdigest(),))
            audit(conn, user["name"], "logout")
        request.session.clear()
        return RedirectResponse("/login", status_code=303)

    @app.post("/passkeys/notice/dismiss")
    def recovery_notice_dismiss(user=Depends(current_user)):
        with transaction(conn):
            db.set_setting(conn, f"recovery_notice:{user['id']}", "")
            db.set_setting(conn, f"passkey_added_notice:{user['id']}", "")
            audit(conn, user["name"], "recovery_notice_dismissed")
        return RedirectResponse("/passkeys", status_code=303)

    @app.post("/settings/language")
    def language_save(user=Depends(current_user), language: str = Form(...)):
        if language not in i18n.LANGUAGES:
            raise HTTPException(400, "Unknown language.")
        save_language(user, language)
        return remember_language(RedirectResponse("/settings", status_code=303), language)

    @app.post("/settings")
    def settings_save(
        user=Depends(current_user),
        monthly_expenses: str = Form(...), emergency_months_min: str = Form("3"), emergency_months_max: str = Form("4"),
        hishtalmut_monthly: str = Form("0"), years_to_retirement: str = Form("30"),
        pension_monthly_contribution: str = Form("0"), pension_conversion_factor: str = Form("200"),
        anomaly_pct: str = Form("5"), assumed_inflation_pct: str = Form("2.5"),
        capital_gains_rate: str = Form("25"), include_surtax: str = Form("0"),
        surtax_threshold: str = Form("721560"), exposure_max_pct: str = Form("70"),
        other_income: list[str] = Form([]), other_income_user: list[int] = Form([]),
    ):
        def read(label: str, text: str, lowest: float, highest: float, whole: bool = False) -> float:
            try:
                value = logic.parse_number(text)
            except ValueError:
                value = math.nan
            if not lowest <= value <= highest or (whole and value != int(value)):
                raise HTTPException(400, f"{label}: type a {'whole ' if whole else ''}number from {lowest:g} to {highest:g}. Nothing was saved.")
            return value

        def read_money(label: str, text: str) -> int:
            try:
                return logic.parse_money(text)
            except ValueError:
                raise HTTPException(400, f"{label}: type an amount such as 12,000. Nothing was saved.")

        expenses = read_money("Monthly living expenses", monthly_expenses)
        lo = read("Emergency fund, minimum months", emergency_months_min, 0.1, 120)
        hi = read("Emergency fund, maximum months", emergency_months_max, 0.1, 120)
        hishtalmut = read_money("Keren Hishtalmut deposit", hishtalmut_monthly)
        years = int(read("Years until retirement", years_to_retirement, 0, 80, whole=True))
        contribution = read_money("Monthly pension deposits", pension_monthly_contribution)
        factor = read("Conversion factor", pension_conversion_factor, 1, 1000)
        inflation = read("Assumed inflation", assumed_inflation_pct, 0, 50)
        anomaly = read("Alert when an estimate moves", anomaly_pct, 0.1, 100)
        cg_rate = read("Capital gains tax rate", capital_gains_rate, 0, 100)
        threshold = read_money("Surtax threshold", surtax_threshold)
        exposure_max = read("Alert when one market is above", exposure_max_pct, 1, 100)
        incomes = []  # blank stays blank: unknown, not zero
        for person, text in zip(other_income_user, other_income):
            amount = read_money("Other taxable income", text) if text.strip() else None
            if amount is not None and amount < 0:
                raise HTTPException(400, "Other taxable income: type an amount such as 12,000. Nothing was saved.")
            incomes.append((person, "" if amount is None else str(amount)))
        if lo > hi:
            raise HTTPException(400, "Emergency fund: the minimum months can't be above the maximum. Nothing was saved.")
        with transaction(conn):
            db.set_setting(conn, "monthly_expenses", str(expenses))
            db.set_setting(conn, "emergency_months_min", f"{lo:g}")
            db.set_setting(conn, "emergency_months_max", f"{hi:g}")
            db.set_setting(conn, "hishtalmut_monthly", str(hishtalmut))
            db.set_setting(conn, "years_to_retirement", str(years))
            db.set_setting(conn, "pension_monthly_contribution", str(contribution))
            db.set_setting(conn, "pension_conversion_factor", f"{factor:g}")
            db.set_setting(conn, "anomaly_pct", f"{anomaly:g}")
            db.set_setting(conn, "assumed_inflation_pct", f"{inflation:g}")
            db.set_setting(conn, "capital_gains_rate", f"{cg_rate:g}")
            db.set_setting(conn, "include_surtax", "1" if include_surtax == "1" else "0")
            db.set_setting(conn, "surtax_threshold", str(threshold))
            db.set_setting(conn, "exposure_max_pct", f"{exposure_max:g}")
            for person, amount in incomes:
                db.set_setting(conn, tax.other_income_key(date.today().year, person), amount)
            audit(conn, user["name"], "settings_saved")
        return RedirectResponse("/settings", status_code=303)

    return app


app = create_app(watch_updater=True) if os.environ.get("FD_NO_AUTOAPP") != "1" else None
