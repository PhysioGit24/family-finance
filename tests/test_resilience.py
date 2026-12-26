"""An outside service or the database failing. No network."""
import http.client
import inspect
import io
import json
import signal
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import date, timedelta
from pathlib import Path

import pytest

from app import alerts, auth, db, i18n, jobs, portfolio, sources
from tests.conftest import row_id

ROOT = Path(__file__).resolve().parent.parent

# Taken at import: conftest's autouse fixtures patch some of these for every test.
FETCHERS = {n: f for n, f in vars(sources).items() if inspect.isfunction(f) and n.startswith(("fetch_", "resource_ids"))}
ARGS = {
    "fetch_price_twelvedata": ("VOO",), "fetch_price_info": ("VOO",), "fetch_price": ("VOO",),
    "fetch_maya_fees": ("1183441", "etf"), "fetch_maya": ("1183441",), "fetch_yahoo_tase": ("ABC",),
    "fetch_range_on": ("yahoo", "VOO", "2025-01-06"), "fetch_price_on": ("maya", "1183441", "2025-01-06"),
    "fetch_fx_on": ("USD", "2025-01-06"), "fetch_maya_name": ("1183441",), "resource_ids": ("gemelnet",),
    "fetch_fund_returns": ("gemelnet", "1"), "fetch_fund_info": ("pensianet", "1"), "fetch_tracks": ("gemelnet",),
}
SHAPES = ["[]", "{}", "null", '"x"', "1", "[null]", "[1]", '{"result": []}', '{"result": {"records": [null]}}',
          '{"result": {"resources": [1]}}', '{"exchangeRates": {"a": 1}}', '{"chart": {"result": {"a": 1}}}',
          '{"meta": [], "values": 1}', '{"Items": 1}', '{"Items": [null]}', '{"month": [1]}', "[" * 100_000]


@pytest.mark.parametrize("name", sorted(FETCHERS))
def test_a_wrong_shape_is_data_or_a_source_error(monkeypatch, name):
    monkeypatch.setenv("FD_TWELVEDATA_KEY", "k")
    monkeypatch.delenv("FD_GEMELNET_RESOURCE", raising=False)
    monkeypatch.delenv("FD_PENSIANET_RESOURCE", raising=False)
    for name_of, fn in FETCHERS.items():  # undo conftest's stubs: they are fetchers under test
        monkeypatch.setattr(sources, name_of, fn)
    for shape in SHAPES:
        monkeypatch.setattr(sources, "_fetch", lambda *a, text=shape, **k: text)
        try:
            FETCHERS[name](*ARGS.get(name, ()))
        except (sources.SourceError, ValueError):
            pass


class Answer(io.BytesIO):
    length = 0


def answering(monkeypatch, outcome):
    def urlopen(req, timeout):
        assert timeout
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome()
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)


def cut_off():
    answer = Answer(b"TIME_PERIOD,OBS_VALUE\n2025-01-02,3.6\n2025-01-03,3")
    answer.length = 7  # what http.client leaves when the connection closes early
    return answer


def http_error(code):
    return urllib.error.HTTPError("https://x", code, "provider words", {}, None)


FAILURES = {
    "timeout": TimeoutError("timed out"),
    "refused": urllib.error.URLError(ConnectionRefusedError()),
    "dns": urllib.error.URLError(socket.gaierror(-2, "Name or service not known")),
    "500": http_error(500), "429": http_error(429),
    "reset": http.client.RemoteDisconnected("closed"),
    "html": lambda: Answer(b"<!doctype html><p>provider words"),
    "empty": lambda: Answer(b""),
    "cut off json": lambda: Answer(b'{"exchangeRates": [{"key": "USD"'),
    "cut off early": cut_off,
    "huge": lambda: Answer(b"1" * 1001),
    "not utf-8": lambda: Answer(b"\xff\xfe"),
}


@pytest.mark.parametrize("failure", FAILURES.values(), ids=FAILURES)
def test_every_way_a_site_fails_is_a_source_error(monkeypatch, failure):
    monkeypatch.setattr(sources, "MAX_BYTES", 1000)
    monkeypatch.setenv("FD_TWELVEDATA_KEY", "k")
    answering(monkeypatch, failure)
    for name, fn in FETCHERS.items():
        monkeypatch.setattr(sources, name, fn)
    for name, fn in FETCHERS.items():
        if name == "fetch_maya_name":  # a suggestion only: None, never an error
            assert fn("1183441") is None
            continue
        with pytest.raises((sources.SourceError, ValueError)):
            fn(*ARGS.get(name, ()))


TOMORROW_PLUS = (date.today() + timedelta(days=3)).isoformat()


@pytest.mark.parametrize("bad", [0, -5, float("nan"), float("inf"), 1e30])
def test_impossible_prices_and_rates_are_left_out(bad):
    assert sources.parse_boi({"exchangeRates": [{"key": "usd", "currentExchangeRate": 3.6, "lastUpdate": "2025-01-02"},
                                                {"key": "eur", "currentExchangeRate": bad, "lastUpdate": "2025-01-02"}]}) == [
        ("2025-01-02", "USD", 3.6)]
    chart = {"chart": {"result": [{"meta": {"currency": "USD"}, "timestamp": [1735776000, 1735862400],
                                   "indicators": {"quote": [{"close": [100, bad]}]}}]}}
    assert sources.parse_yahoo(chart)[1] == [("2025-01-02", 100.0)]
    for parse, data in ((sources.parse_maya_fund, [{"sellPrice": bad, "tradeDate": "2025-01-02"}]),
                        (sources.parse_maya_security, {"Items": [{"CloseRate": bad, "TradeDate": "02/01/2025"}]}),
                        (sources.parse_twelvedata, {"meta": {}, "values": [{"datetime": "2025-01-02", "close": bad}]})):
        with pytest.raises(sources.SourceError):
            parse(data)


@pytest.mark.parametrize("day", [TOMORROW_PLUS, "2025-13-01", "soon"])
def test_a_date_that_has_not_come_or_is_no_date_is_not_stored(day):
    with pytest.raises((sources.SourceError, ValueError)):
        sources.parse_maya_fund([{"sellPrice": 100, "tradeDate": day}])


def test_impossible_returns_and_index_values_are_left_out():
    rows = [{"REPORT_PERIOD": p, "MONTHLY_YIELD": v} for p, v in
            ((202501, -3), (202502, "NaN"), (202503, -100), (210001, 1))]
    assert sources.parse_fund_returns({"result": {"records": rows}}) == [("2025-01", -3.0)]
    cpi = {"month": [{"date": [{"year": 2025, "month": m, "currBase": {"baseDesc": "a", "value": v}}
                              for m, v in ((1, 100), (2, 0), (3, float("nan")))]}]}
    assert sources.parse_cbs_cpi(cpi) == [("2025-01", 100.0)]


def test_the_job_carries_on_past_a_wrongly_shaped_answer(conn, monkeypatch, tmp_path):
    for name in ("fetch_tase_list", "fetch_tracks", "fetch_fx_on"):
        monkeypatch.setattr(sources, name, FETCHERS[name])
    conn.execute("INSERT INTO users (name, created_at) VALUES ('Alex', 'x')")
    conn.execute("INSERT INTO accounts (name, bucket, currency, price_source, symbol, shares) "
                 "VALUES ('Fund', 'long_term', 'ILS', 'yahoo', 'VOO', NULL)")
    then = date.today() - timedelta(days=7)
    conn.execute("INSERT INTO snapshots (id, account_id, date, balance, kind, created_at) VALUES (new_id(), ?, ?, 100000, 'entered', ?)",
                 (row_id(conn, "accounts", 1), then.isoformat(), then.isoformat()))
    conn.commit()
    chart = json.dumps({"chart": {"result": [{"meta": {"currency": "ILS"}, "timestamp": [int(time.time()) - 7 * 86400, int(time.time())],
                                              "indicators": {"quote": [{"close": [100, 110]}]}}]}})

    def fetch(url, headers=None, body=None):
        if "yahoo" in url:
            return chart
        return "[1]" if "boi.org" in url else '{"month": [1]}' if "cbs" in url else "null"
    monkeypatch.setattr(sources, "_fetch", fetch)

    jobs.daily(conn, full=True)

    status = {r["source"]: r["last_error"] for r in conn.execute("SELECT * FROM source_status")}
    assert status["Bank of Israel rates"] and status["CBS consumer price index"] and status["TASE fund list"]
    assert status["yahoo VOO"] is None
    assert conn.execute("SELECT COUNT(*) FROM snapshots WHERE kind = 'estimated'").fetchone()[0] == 1
    assert list((tmp_path / "backup").glob("alloc-*.db"))
    assert db.get_setting(conn, "full_run_day")


def test_a_null_currency_does_not_reach_the_database():
    chart = {"chart": {"result": [{"meta": {"currency": None}, "timestamp": [1735776000],
                                   "indicators": {"quote": [{"close": [1]}]}}]}}
    assert sources.parse_yahoo(chart)[0] == ""
    assert sources.parse_twelvedata({"meta": {"currency": None}, "values": [{"datetime": "2025-01-02", "close": 1}]})[0] == ""


@pytest.mark.parametrize("failure", FAILURES.values(), ids=FAILURES)
def test_ntfy_down_leaves_the_alert_to_be_sent_again(conn, monkeypatch, failure):
    monkeypatch.setenv("FD_NTFY_URL", "https://ntfy.invalid/topic")
    conn.execute("INSERT INTO alerts (id, key, kind, message, created_at) VALUES (new_id(), 'k', 'stale', 'm', 'x')")
    conn.commit()
    answering(monkeypatch, failure)
    try:
        sent = alerts.notify(conn)  # an answer's body is never read for meaning: any 2xx counts
    except Exception:
        sent = False
    assert conn.execute("SELECT notified FROM alerts").fetchone()[0] == int(sent)
    assert not conn.in_transaction
    assert alerts.ping("x") is sent


# ---- The database failing, with a second real process ----------------------

QUIET_NET = """
import os, resource, signal, sys
from app import db, jobs, sources
def down(*a, **k): raise sources.SourceError("no network in tests")
sources._fetch = down
conn = db.connect()
db.init(conn)
"""


def child(code: str, **kwargs):
    return subprocess.run([sys.executable, "-c", QUIET_NET + code], cwd=ROOT, capture_output=True, text=True, timeout=20, **kwargs)


def healthy(conn):
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert not conn.execute("PRAGMA foreign_key_check").fetchall()
    assert not conn.in_transaction


def test_a_save_killed_half_way_leaves_nothing(conn):
    done = child("""
conn.execute("PRAGMA cache_size = 1")  # the rows reach the disk before the commit
with db.transaction(conn):
    for i in range(2000):
        db.set_setting(conn, f"k{i}", "x" * 500)
    os.kill(os.getpid(), signal.SIGKILL)
""")
    assert done.returncode == -signal.SIGKILL, done.stderr
    healthy(conn)
    assert db.get_setting(conn, "k0") == ""


def test_a_daily_job_killed_half_way_runs_again_in_full(conn):
    conn.execute("INSERT INTO users (name, created_at) VALUES ('Alex', 'x')")
    conn.commit()
    done = child("sources.fetch_cbs_cpi = lambda: os.kill(os.getpid(), signal.SIGKILL)\njobs.daily(conn)")
    assert done.returncode == -signal.SIGKILL, done.stderr
    healthy(conn)
    assert not db.get_setting(conn, "full_run_day")
    done = child("jobs.daily(conn)")
    assert done.returncode == 0, done.stderr
    healthy(conn)
    assert db.get_setting(conn, "full_run_day")


@pytest.mark.parametrize("trouble", ["locked", "full", "read-only"])
def test_a_save_that_cannot_be_written_leaves_nothing_and_the_connection_works(conn, trouble):
    conn.execute("PRAGMA busy_timeout = 100")
    holder = None
    if trouble == "locked":
        holder = subprocess.Popen(
            [sys.executable, "-c", "import sqlite3, sys; c = sqlite3.connect(sys.argv[1], isolation_level=None); "
             "c.execute('BEGIN IMMEDIATE'); print('held', flush=True); sys.stdin.read()", db.db_path()],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        assert holder.stdout.readline() == "held\n"
    elif trouble == "full":
        conn.execute(f"PRAGMA max_page_count = {conn.execute('PRAGMA page_count').fetchone()[0]}")
    else:
        conn.execute("PRAGMA query_only = ON")
    try:
        with pytest.raises(sqlite3.OperationalError):
            with db.transaction(conn):
                db.set_setting(conn, "first", "1")
                db.set_setting(conn, "second", "x" * 100_000)
        assert not conn.in_transaction
        assert db.get_setting(conn, "first") == ""  # reading still works
    finally:
        if holder:
            holder.communicate("", timeout=10)
    conn.execute("PRAGMA max_page_count = 1000000")
    conn.execute("PRAGMA query_only = OFF")
    with db.transaction(conn):
        db.set_setting(conn, "first", "1")
    healthy(conn)


def test_a_disk_that_fills_under_a_save(conn):
    done = child("""
import sqlite3
signal.signal(signal.SIGXFSZ, signal.SIG_IGN)  # so the write fails, as on a full disk
resource.setrlimit(resource.RLIMIT_FSIZE, (os.path.getsize(db.db_path()) + 65536,) * 2)
try:
    with db.transaction(conn):
        for i in range(4000):
            db.set_setting(conn, f"k{i}", "x" * 500)
except sqlite3.OperationalError:
    assert not conn.in_transaction and db.get_setting(conn, "k0") == ""
    sys.exit(3)
""")
    assert done.returncode == 3, done.stderr
    healthy(conn)
    assert db.get_setting(conn, "k0") == ""


# ---- What the person sees when the database fails --------------------------

SAVE_EN, SAVE_HE = "That couldn't be saved right now. Try again in a minute.", "לא הצלחנו לשמור כרגע. נסו שוב בעוד דקה."
READ_EN = "The app couldn't read its data right now. Try again in a minute."
READ_HE = "לא הצלחנו לקרוא את הנתונים כרגע. נסו שוב בעוד דקה."


@pytest.fixture
def shared(monkeypatch):
    """The connections the app opens; asked for before `client`, so its own is the first."""
    made, connect = [], db.connect

    def keep(*a, **k):
        made.append(connect(*a, **k))
        return made[-1]
    monkeypatch.setattr(db, "connect", keep)
    return made


def save(client, language="en"):
    return client.post("/settings/language", data={"language": language}, follow_redirects=False)


@pytest.mark.parametrize("language,message", [("en", SAVE_EN), ("he", SAVE_HE)])
@pytest.mark.parametrize("trouble", ["locked", "full", "read-only"])
def test_a_failed_save_says_so(shared, client, capsys, trouble, language, message):
    app_conn = shared[0]
    client.cookies.set("lang", language, domain="testserver.local")  # no real session here
    app_conn.execute("PRAGMA busy_timeout = 100")
    holder = None
    if trouble == "locked":
        holder = subprocess.Popen(
            [sys.executable, "-c", "import sqlite3, sys; c = sqlite3.connect(sys.argv[1], isolation_level=None); "
             "c.execute('BEGIN IMMEDIATE'); print('held', flush=True); sys.stdin.read()", db.db_path()],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        assert holder.stdout.readline() == "held\n"
    elif trouble == "full":
        app_conn.execute(f"PRAGMA max_page_count = {app_conn.execute('PRAGMA page_count').fetchone()[0]}")
    else:
        app_conn.execute("PRAGMA query_only = ON")
    try:
        for _ in range(500):  # a full database still has room in its last pages
            r = save(client, language)
            if r.status_code != 303:
                break
        assert r.status_code == 503
        assert message in r.text.replace("&#39;", "'")
        assert f'<html lang="{language}"' in r.text
        assert r.headers["Content-Security-Policy"] and r.headers["Cache-Control"] == "no-store"
        assert not app_conn.in_transaction
        assert "database: " in capsys.readouterr().err
    finally:
        if holder:
            holder.communicate("", timeout=10)
    app_conn.execute("PRAGMA max_page_count = 1000000")
    app_conn.execute("PRAGMA query_only = OFF")
    assert save(client, language).status_code == 303
    healthy(app_conn)


def test_a_script_reads_a_failed_save_as_json(shared, client):
    shared[0].execute("PRAGMA query_only = ON")
    r = client.post("/auth/login/options")
    assert r.status_code == 503 and r.json() == {"detail": SAVE_EN}
    assert i18n.JS[SAVE_EN] == SAVE_HE  # webauthn.js translates `detail` itself


def database_error(code, text="database is locked"):
    error = sqlite3.OperationalError(text)
    error.sqlite_errorcode = code

    def fail(*a, **k):
        raise error
    return fail


@pytest.mark.parametrize("language,message", [("en", READ_EN), ("he", READ_HE)])
def test_a_page_that_cannot_be_read_says_so(client, monkeypatch, language, message):
    client.cookies.set("lang", language, domain="testserver.local")
    monkeypatch.setattr(portfolio, "prices_as_of", database_error(sqlite3.SQLITE_IOERR | 1 << 8))
    r = client.get("/settings")
    assert r.status_code == 503 and message in r.text.replace("&#39;", "'")


def test_the_error_page_does_not_need_the_persons_language(client, monkeypatch):
    client.app.dependency_overrides.clear()
    monkeypatch.setattr(auth, "session_user", database_error(sqlite3.SQLITE_BUSY))
    r = client.get("/")
    assert r.status_code == 503 and READ_EN in r.text.replace("&#39;", "'")  # the language cookie


def test_a_bug_in_a_query_is_still_a_crash(client, monkeypatch):
    monkeypatch.setattr(portfolio, "prices_as_of", database_error(sqlite3.SQLITE_ERROR, "no such table: x"))
    with pytest.raises(sqlite3.OperationalError, match="no such table"):
        client.get("/settings")
