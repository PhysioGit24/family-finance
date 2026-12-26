"""SQLite storage. Money is stored as integer agorot (1 ILS = 100)."""
import json
import os
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone

BUCKETS = {
    "emergency": "Emergency fund",
    "short_term": "Short-term savings",
    "long_term": "Long-term savings",
    "hishtalmut": "Keren Hishtalmut",
    "pension": "Pension",
}

# Raise with every schema change: an older Alloc refuses a newer backup (app/backup.py).
SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS credentials (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    credential_id BLOB NOT NULL UNIQUE,
    public_key BLOB NOT NULL,
    sign_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS invites (
    code_hash TEXT PRIMARY KEY,
    user_name TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    used INTEGER NOT NULL DEFAULT 0
);
-- Sign-ins live on the server, so signing out (or deleting a row) ends a session for real.
-- Only a hash of the random token is stored; the cookie carries the token itself.
CREATE TABLE IF NOT EXISTS login_sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
-- WebAuthn challenges: single use, five minutes.
CREATE TABLE IF NOT EXISTS auth_challenges (
    handle_hash TEXT PRIMARY KEY,
    purpose TEXT NOT NULL,
    challenge TEXT NOT NULL,
    invite_hash TEXT,
    expires_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    bucket TEXT NOT NULL,
    institution TEXT NOT NULL DEFAULT '',
    owner TEXT NOT NULL DEFAULT 'joint',
    track TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1
);
-- One account (one statement, one entered balance history) can hold several funds.
-- Each holding is tracked and priced independently; the account's own total is the
-- sum of its holdings' current values once it has any.
CREATE TABLE IF NOT EXISTS holdings (
    id INTEGER PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    name TEXT NOT NULL,
    price_source TEXT NOT NULL DEFAULT '',
    symbol TEXT NOT NULL DEFAULT '',
    currency TEXT NOT NULL DEFAULT 'ILS',
    target_pct REAL NOT NULL DEFAULT 0,
    unit_price INTEGER,
    active INTEGER NOT NULL DEFAULT 1
);
-- Every buy and sell imported from a broker file; the estimated lot is a buy with estimated = 1.
CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    date TEXT NOT NULL,
    action TEXT NOT NULL,
    units REAL NOT NULL,
    amount INTEGER NOT NULL,
    fee INTEGER NOT NULL DEFAULT 0,
    estimated INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS goals (
    id INTEGER PRIMARY KEY,
    bucket TEXT NOT NULL,
    name TEXT NOT NULL,
    target_amount INTEGER NOT NULL,
    target_date TEXT,
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
-- The household's RiseUp code, encrypted (app/riseup.py). Never in settings, which a page prints.
CREATE TABLE IF NOT EXISTS riseup_connection (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    token_encrypted BLOB NOT NULL,
    connected_by TEXT NOT NULL,
    connected_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY,
    month TEXT NOT NULL UNIQUE,
    savings_amount INTEGER NOT NULL DEFAULT 0,
    answers TEXT NOT NULL DEFAULT '{}',
    notes TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'draft',
    created_at TEXT NOT NULL,
    approved_at TEXT
);
CREATE TABLE IF NOT EXISTS approvals (
    session_id INTEGER NOT NULL REFERENCES sessions(id),
    user_id INTEGER NOT NULL REFERENCES users(id),
    approved_at TEXT NOT NULL,
    PRIMARY KEY (session_id, user_id)
);
CREATE TABLE IF NOT EXISTS allocations (
    session_id INTEGER NOT NULL REFERENCES sessions(id),
    bucket TEXT NOT NULL,
    amount INTEGER NOT NULL,
    PRIMARY KEY (session_id, bucket)
);
CREATE TABLE IF NOT EXISTS withdrawals (
    id INTEGER PRIMARY KEY,
    session_id INTEGER NOT NULL REFERENCES sessions(id),
    bucket TEXT NOT NULL,
    amount INTEGER NOT NULL CHECK (amount > 0),
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS snapshots (
    id INTEGER PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    date TEXT NOT NULL,
    balance INTEGER NOT NULL,
    kind TEXT NOT NULL DEFAULT 'entered',
    session_id INTEGER REFERENCES sessions(id),
    created_at TEXT NOT NULL
    -- holding_id (added by migration below): NULL means this snapshot is the account's
    -- own balance; set means it is one holding's balance within a multi-fund account.
);
CREATE TABLE IF NOT EXISTS transfers (
    id INTEGER PRIMARY KEY,
    session_id INTEGER NOT NULL REFERENCES sessions(id),
    description TEXT NOT NULL,
    amount INTEGER NOT NULL,
    done INTEGER NOT NULL DEFAULT 0,
    done_at TEXT
);
CREATE TABLE IF NOT EXISTS market_data (
    source TEXT NOT NULL,
    symbol TEXT NOT NULL,
    date TEXT NOT NULL,          -- YYYY-MM-DD for prices, YYYY-MM for monthly returns
    kind TEXT NOT NULL,          -- price | monthly_return (percent)
    value REAL NOT NULL,
    currency TEXT NOT NULL DEFAULT '',
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (source, symbol, date, kind)
);
CREATE TABLE IF NOT EXISTS fx (
    date TEXT NOT NULL,
    currency TEXT NOT NULL,
    rate REAL NOT NULL,          -- ILS per 1 unit
    PRIMARY KEY (date, currency)
);
CREATE TABLE IF NOT EXISTS source_status (
    source TEXT PRIMARY KEY,
    last_try TEXT,
    last_ok TEXT,
    last_error TEXT
);
-- How many prices in use had been fetched by noon UTC each day (app/watch.py).
CREATE TABLE IF NOT EXISTS price_runs (
    day TEXT PRIMARY KEY,
    fetched INTEGER NOT NULL,
    total INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS fund_list (
    number TEXT PRIMARY KEY,
    name_he TEXT NOT NULL,
    name_en TEXT NOT NULL,
    symbol TEXT NOT NULL,
    kind TEXT NOT NULL,
    search TEXT NOT NULL,
    isin TEXT NOT NULL DEFAULT '',
    symbol_en TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS fund_fees (
    number TEXT PRIMARY KEY,
    fee REAL,                    -- percent per year: management + trustee + variable; NULL = last check failed
    abroad REAL NOT NULL DEFAULT 0,  -- share of the fund abroad, 0 to 1
    checked TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS fund_tracks (  -- Pensia-Net / Gemel-Net funds, latest month (track_list.py)
    source TEXT NOT NULL,            -- 'pensianet' | 'gemelnet'
    number TEXT NOT NULL,
    name TEXT NOT NULL,
    manager TEXT NOT NULL,
    classification TEXT NOT NULL,
    specialization TEXT NOT NULL,
    sub_specialization TEXT NOT NULL,
    period TEXT NOT NULL,            -- YYYY-MM of the data
    r12 REAL, r36 REAL, r60 REAL,    -- cumulative return %, NULL when the fund is too young
    search TEXT NOT NULL,
    updated TEXT NOT NULL,
    PRIMARY KEY (source, number)
);
CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY,
    key TEXT NOT NULL UNIQUE,    -- one open alert per condition
    kind TEXT NOT NULL,
    message TEXT NOT NULL,
    created_at TEXT NOT NULL,
    notified INTEGER NOT NULL DEFAULT 0,
    resolved_at TEXT
);
CREATE TABLE IF NOT EXISTS net_items (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,          -- asset | liability
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS net_values (
    id INTEGER PRIMARY KEY,
    item_id INTEGER NOT NULL REFERENCES net_items(id),
    date TEXT NOT NULL,
    value INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,
    user TEXT NOT NULL,
    action TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT ''
);

-- History is append-only: snapshots and the audit log can never be changed or removed.
CREATE TRIGGER IF NOT EXISTS snapshots_no_update BEFORE UPDATE ON snapshots
BEGIN SELECT RAISE(ABORT, 'snapshots are append-only'); END;
CREATE TRIGGER IF NOT EXISTS snapshots_no_delete BEFORE DELETE ON snapshots
BEGIN SELECT RAISE(ABORT, 'snapshots are append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;

CREATE TRIGGER IF NOT EXISTS net_values_no_update BEFORE UPDATE ON net_values
BEGIN SELECT RAISE(ABORT, 'history is append-only'); END;
CREATE TRIGGER IF NOT EXISTS net_values_no_delete BEFORE DELETE ON net_values
BEGIN SELECT RAISE(ABORT, 'history is append-only'); END;

-- An approved month is locked.
CREATE TRIGGER IF NOT EXISTS sessions_locked BEFORE UPDATE ON sessions
WHEN OLD.status = 'approved'
BEGIN SELECT RAISE(ABORT, 'approved months are locked'); END;
CREATE TRIGGER IF NOT EXISTS allocations_locked_ins BEFORE INSERT ON allocations
WHEN (SELECT status FROM sessions WHERE id = NEW.session_id) = 'approved'
BEGIN SELECT RAISE(ABORT, 'approved months are locked'); END;
CREATE TRIGGER IF NOT EXISTS allocations_locked_del BEFORE DELETE ON allocations
WHEN (SELECT status FROM sessions WHERE id = OLD.session_id) = 'approved'
BEGIN SELECT RAISE(ABORT, 'approved months are locked'); END;
CREATE TRIGGER IF NOT EXISTS allocations_locked_upd BEFORE UPDATE ON allocations
WHEN EXISTS (SELECT 1 FROM sessions WHERE id IN (OLD.session_id, NEW.session_id) AND status = 'approved')
BEGIN SELECT RAISE(ABORT, 'approved months are locked'); END;
CREATE TRIGGER IF NOT EXISTS withdrawals_locked_ins BEFORE INSERT ON withdrawals
WHEN (SELECT status FROM sessions WHERE id = NEW.session_id) = 'approved'
BEGIN SELECT RAISE(ABORT, 'approved months are locked'); END;
CREATE TRIGGER IF NOT EXISTS withdrawals_locked_del BEFORE DELETE ON withdrawals
WHEN (SELECT status FROM sessions WHERE id = OLD.session_id) = 'approved'
BEGIN SELECT RAISE(ABORT, 'approved months are locked'); END;
CREATE TRIGGER IF NOT EXISTS withdrawals_locked_upd BEFORE UPDATE ON withdrawals
WHEN EXISTS (SELECT 1 FROM sessions WHERE id IN (OLD.session_id, NEW.session_id) AND status = 'approved')
BEGIN SELECT RAISE(ABORT, 'approved months are locked'); END;
CREATE TRIGGER IF NOT EXISTS approvals_locked_ins BEFORE INSERT ON approvals
WHEN (SELECT status FROM sessions WHERE id = NEW.session_id) = 'approved'
BEGIN SELECT RAISE(ABORT, 'approved months are locked'); END;
CREATE TRIGGER IF NOT EXISTS approvals_locked_upd BEFORE UPDATE ON approvals
WHEN EXISTS (SELECT 1 FROM sessions WHERE id IN (OLD.session_id, NEW.session_id) AND status = 'approved')
BEGIN SELECT RAISE(ABORT, 'approved months are locked'); END;
CREATE TRIGGER IF NOT EXISTS approvals_locked_del BEFORE DELETE ON approvals
WHEN (SELECT status FROM sessions WHERE id = OLD.session_id) = 'approved'
BEGIN SELECT RAISE(ABORT, 'approved months are locked'); END;
CREATE TRIGGER IF NOT EXISTS transfers_locked_ins BEFORE INSERT ON transfers
WHEN (SELECT status FROM sessions WHERE id = NEW.session_id) = 'approved'
BEGIN SELECT RAISE(ABORT, 'approved months are locked'); END;
-- Ticking a transfer on or off (with what was really bought) is the one change allowed after approval.
CREATE TRIGGER IF NOT EXISTS transfers_locked_upd BEFORE UPDATE ON transfers
WHEN EXISTS (SELECT 1 FROM sessions WHERE id IN (OLD.session_id, NEW.session_id) AND status = 'approved')
 AND (NEW.done = OLD.done OR NEW.id != OLD.id OR NEW.description != OLD.description OR NEW.session_id != OLD.session_id)
BEGIN SELECT RAISE(ABORT, 'approved months are locked'); END;
CREATE TRIGGER IF NOT EXISTS transfers_locked_del BEFORE DELETE ON transfers
WHEN (SELECT status FROM sessions WHERE id = OLD.session_id) = 'approved'
BEGIN SELECT RAISE(ABORT, 'approved months are locked'); END;
CREATE TRIGGER IF NOT EXISTS snapshots_locked BEFORE INSERT ON snapshots
WHEN NEW.session_id IS NOT NULL
 AND (SELECT status FROM sessions WHERE id = NEW.session_id) = 'approved'
BEGIN SELECT RAISE(ABORT, 'approved months are locked'); END;
"""

DEFAULT_SETTINGS = {
    "monthly_expenses": "0",
    "emergency_months_min": "3",
    "emergency_months_max": "4",
    "hishtalmut_monthly": "0",
    "years_to_retirement": "30",
    "pension_monthly_contribution": "0",
    "pension_conversion_factor": "200",
    "anomaly_pct": "5",
    "calc_band_pct": "10",     # a fund is balanced within ±this % of its target (relative)
    "calc_fee": "0",           # agorot per trade
    "calc_min_trade": "0",     # agorot; smaller trades are skipped
    "calc_reserve": "0",       # agorot always left uninvested, for a broker that asks for it
    "assumed_inflation_pct": "2.5",  # long-run developed-market assumption; used to turn a
                                      # fund's raw historical yield into a "real returns" rate
    "capital_gains_rate": "25",      # % tax on real capital gains (Israeli individuals)
    "include_surtax": "0",           # מס יסף (3% + 2% above the threshold), per person
    "surtax_threshold": "72156000",  # agorot (₪721,560/year); frozen 2025-2027, update when it changes
    "exposure_max_pct": "70",        # alert when one market is above this % of all the money
}

# Columns added after the first release: (table, column, definition).
MIGRATIONS = [
    ("accounts", "monthly_deposit", "INTEGER"),                # pension/Hishtalmut; NULL = not set
    ("fund_list", "isin", "TEXT NOT NULL DEFAULT ''"),
    ("fund_list", "symbol_en", "TEXT NOT NULL DEFAULT ''"),
    ("accounts", "price_source", "TEXT NOT NULL DEFAULT ''"),  # '' | yahoo | gemelnet | pensianet
    ("accounts", "symbol", "TEXT NOT NULL DEFAULT ''"),        # ticker or fund id at that source
    ("accounts", "currency", "TEXT NOT NULL DEFAULT 'ILS'"),   # currency the source quotes in
    ("accounts", "opened_on", "TEXT"),                         # Hishtalmut liquidity is 6 years after
    ("accounts", "portfolio", "TEXT NOT NULL DEFAULT ''"),     # '' = follows bucket | ira | none
    ("accounts", "target_pct", "REAL NOT NULL DEFAULT 0"),     # calculator target share of its portfolio
    ("accounts", "unit_price", "INTEGER"),                     # agorot per unit, typed in when no ticker price
    ("snapshots", "holding_id", "INTEGER REFERENCES holdings(id)"),
    ("accounts", "shares", "REAL"),                            # units owned; only meaningful with price_source='yahoo'
    ("accounts", "invested", "INTEGER"),                       # agorot, cost basis typed in; for gain/loss vs current value
    ("accounts", "tax_method", "TEXT NOT NULL DEFAULT ''"),    # '' | ils_cpi | foreign_fx - see app/tax.py
    ("accounts", "invested_date", "TEXT"),                     # purchase date (or weighted average); for CPI/FX lookup
    ("accounts", "tax_currency", "TEXT NOT NULL DEFAULT ''"),  # foreign_fx: the currency the fund's tax is linked to
    ("accounts", "invested_fx", "INTEGER"),                    # cost basis in the fund's own currency (foreign_fx method)
    ("accounts", "exposure_market", "TEXT NOT NULL DEFAULT ''"),    # us_large|us_tech|global|israel|emerging|gold|crypto|bonds|cash|other
    ("accounts", "exposure_currency", "TEXT NOT NULL DEFAULT ''"),  # USD|ILS|EUR|other
    # Gain since a fund was entered, for when "invested" is blank - kept by app/gains.py.
    ("accounts", "tracked_since", "TEXT"),
    ("accounts", "tracked_units", "REAL"),
    ("accounts", "tracked_basis", "INTEGER"),                  # agorot
    ("accounts", "tracked_fx", "REAL"),                        # ILS per unit of the fund's currency on the purchase date
    ("accounts", "exposure_index", "TEXT NOT NULL DEFAULT ''"),     # a makeup.PROFILES key; '' = recognise it from the name
    # A transfer's fund, so ticking it off adds the units and money to that fund.
    ("transfers", "account_id", "INTEGER REFERENCES accounts(id)"),
    ("transfers", "units", "REAL"),                            # planned units (a sell is still positive)
    ("transfers", "action", "TEXT NOT NULL DEFAULT 'buy'"),    # buy | sell | move
    ("transfers", "applied", "TEXT"),                          # JSON of what ticking it changed, to undo exactly
    ("transfers", "holding_id", "INTEGER REFERENCES holdings(id)"),  # the fund, when it sits inside a multi-fund account
    ("users", "language", "TEXT NOT NULL DEFAULT 'en'"),     # en | he, each person's own (app/i18n.py)
    ("credentials", "label", "TEXT DEFAULT ''"),              # "Chrome on Android", editable by its owner
    ("credentials", "last_used_at", "TEXT"),
    ("login_sessions", "credential_id", "INTEGER"),           # credentials.id that started the sign-in
]


# One-time best-effort exposure tags for well-known funds (matched case-insensitively
# against name/symbol/track in init()'s backfill) - (needle, market, currency). Lives
# here, not in app/exposure.py, so this module doesn't need to import anything from
# the rest of the app (it's the lowest-level module; everything else imports from it).
EXPOSURE_RULES: list[tuple[str, str, str]] = [
    ("s&p 500", "us_large", "USD"), ("sp 500", "us_large", "USD"),
    ("nasdaq-100", "us_tech", "USD"), ("nasdaq 100", "us_tech", "USD"),
    ("qqq", "us_tech", "USD"), ("soxq", "us_tech", "USD"), ("aapl", "us_tech", "USD"), ("msft", "us_tech", "USD"),
    ("nvda", "us_tech", "USD"), ("tsm", "us_tech", "USD"),
    ("acwi", "global", "USD"),
    ("ibit", "crypto", "USD"), ("fbtc", "crypto", "USD"),
    ("sgol", "gold", "USD"), ("gldm", "gold", "USD"),
]


def app_name() -> str:
    return os.environ.get("FD_APP_NAME", "").strip() or "Alloc"


def local_mode() -> bool:
    """The phone version (web/): one person and no sign-in."""
    return os.environ.get("FD_LOCAL") == "1"


def prices_on() -> bool:
    """A server always looks prices up; the phone only when built with a relay (web/boot.py)."""
    return not local_mode() or os.environ.get("FD_PRICES") == "1"


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def db_path() -> str:
    return os.environ.get("FD_DB_PATH", os.path.join(os.getcwd(), "data", "finance.db"))


_last_id = 0
_id_lock = threading.Lock()


def new_id() -> int:
    """A row ID that sorts by time, is unlikely to clash between devices and fits in a JavaScript number."""
    global _last_id
    with _id_lock:
        _last_id = max(((time.time_ns() // 1_000_000) << 10) | secrets.randbits(10), _last_id + 1)
        return _last_id


ID_TABLES = ("users", "credentials", "accounts", "holdings", "trades", "goals", "sessions", "withdrawals",
             "snapshots", "transfers", "alerts", "net_items", "net_values", "audit_log")


def connect(path: str | None = None) -> sqlite3.Connection:
    path = path or db_path()
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    # One shared connection; the web app serialises requests (see main.guard).
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.create_function("new_id", 0, new_id)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA recursive_triggers = ON")  # or INSERT OR REPLACE would get past the no-delete triggers
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def init(conn: sqlite3.Connection) -> None:
    global _last_id
    conn.executescript(SCHEMA)
    for table, column, definition in MIGRATIONS:
        have = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        if column not in have:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
    for key, value in DEFAULT_SETTINGS.items():
        conn.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (key, value))
    # One-time data backfill, not a schema change: only ever sets an empty value, so
    # anything the user has explicitly chosen (including clearing it back to blank) is
    # never overwritten by a later run. ILS-currency funds default to the CPI method,
    # everything else to the foreign-currency method - see app/tax.py.
    conn.execute(
        "UPDATE accounts SET tax_method = CASE WHEN UPPER(currency) = 'ILS' THEN 'ils_cpi' ELSE 'foreign_fx' END "
        "WHERE tax_method = ''"
    )
    # Same idea, for exposure tagging: only ever fills an empty value, matched against
    # the fund's own name/symbol/track text. Anything that matches no rule stays
    # untagged on purpose - never guessed as "other".
    # "MSCI Europe" used to be taken for a world fund, from the "MSCI" in its name.
    conn.execute("UPDATE accounts SET exposure_market = 'europe' WHERE exposure_market = 'global' AND name LIKE '%msci europe%'")
    for row in conn.execute("SELECT id, name, symbol, track FROM accounts WHERE exposure_market = ''").fetchall():
        haystack = f"{row['name']} {row['symbol']} {row['track']}".lower()
        for needle, market, currency in EXPOSURE_RULES:
            if needle in haystack:
                conn.execute(
                    "UPDATE accounts SET exposure_market = ?, exposure_currency = ? WHERE id = ?",
                    (market, currency, row["id"]),
                )
                break
    # Once: mutual fund prices were cached in agorot as if shekels, and the right ones would be refused as a
    # unit mix-up. The one listed stock numbered like a fund was always right. Same commit as the key.
    # shortcut: balances already saved at the wrong price stay, snapshots can't be edited; costs are corrected.
    fund = ("symbol GLOB '5[0-9][0-9][0-9][0-9][0-9][0-9]' "
            "AND symbol NOT IN (SELECT number FROM fund_list WHERE kind != 'fund')")
    if not get_setting(conn, "maya_funds_rescaled"):
        conn.execute(f"UPDATE market_data SET value = value / 100 WHERE source = 'maya' AND kind = 'price' AND {fund}")
        set_setting(conn, "maya_funds_rescaled", "1")
    # Its own key: an install that already divided the prices still has the wrong costs.
    if not get_setting(conn, "maya_costs_rescaled"):
        _rescale_costs(conn, fund)
        set_setting(conn, "maya_costs_rescaled", "1")
    if conn.execute("PRAGMA user_version").fetchone()[0] < SCHEMA_VERSION:
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    conn.commit()
    # New IDs stay above the stored ones even if the clock was set back since they were made.
    newest = max(conn.execute(f"SELECT COALESCE(MAX(id), 0) FROM {table}").fetchone()[0] for table in ID_TABLES)
    with _id_lock:
        _last_id = max(_last_id, newest)


def _rescale_costs(conn: sqlite3.Connection, fund: str) -> None:
    """The cost of a fund was worked out from those 100x prices too (accounts.tracked_basis)."""
    bought: dict[int, int] = {}  # real money of ticked purchases, as in gains._ticks (db can't import gains)
    ticked: dict[int, float] = {}  # and the units they added
    for t in conn.execute("SELECT amount, applied FROM transfers WHERE applied IS NOT NULL"):
        applied = json.loads(t["applied"])
        if (applied.get("shares") or 0) > 0:
            account = applied.get("account_id")
            bought[account] = bought.get(account, 0) + (applied.get("invested") or t["amount"])
            ticked[account] = ticked.get(account, 0) + applied["shares"]
    for acc in conn.execute(
        "SELECT id, shares, tracked_basis, (SELECT value FROM market_data m WHERE m.source = 'maya' AND m.kind = 'price' "
        "AND m.symbol = accounts.symbol ORDER BY m.date DESC LIMIT 1) AS price FROM accounts "
        f"WHERE price_source = 'maya' AND shares > 0 AND tracked_basis IS NOT NULL AND {fund}"
    ).fetchall():
        real = bought.get(acc["id"], 0)
        loose, rest = acc["shares"] - ticked.get(acc["id"], 0), acc["tracked_basis"] - real  # not ticked
        # Only a cost over 10 times what the units are worth came from a wrong price: a broker file's is real.
        worth = (acc["price"] or 0) * 100  # of one unit
        if worth and (acc["tracked_basis"] > 10 * acc["shares"] * worth or loose > 0.01 and rest > 10 * loose * worth):
            conn.execute("UPDATE accounts SET tracked_basis = ? WHERE id = ?",
                         (round(rest / 100 + real), acc["id"]))


@contextmanager
def transaction(conn: sqlite3.Connection):
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def audit(conn: sqlite3.Connection, user: str, action: str, detail: dict | str = "") -> None:
    if isinstance(detail, dict):
        detail = json.dumps(detail, ensure_ascii=False)
    conn.execute(
        "INSERT INTO audit_log (id, ts, user, action, detail) VALUES (new_id(), ?, ?, ?, ?)",
        (now(), user, action, detail),
    )


def get_setting(conn: sqlite3.Connection, key: str) -> str:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else DEFAULT_SETTINGS.get(key, "")


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
