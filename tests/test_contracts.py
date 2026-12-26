"""Contracts every route keeps. The route list comes from the app, so a new route is covered by itself."""
import re
import sqlite3
import urllib.request

import pytest
from fastapi.routing import APIRoute

from app import alerts, auth, db, logic, riseup, sources
from scripts import seed_demo
from tests.test_brokers import psagot_upload

PUBLIC = {
    ("GET", "/manifest.json"), ("GET", "/healthz"), ("GET", "/login"), ("GET", "/register"), ("POST", "/language"),
    ("POST", "/auth/register/options"), ("POST", "/auth/register/verify"),
    ("POST", "/auth/login/options"), ("POST", "/auth/login/verify"), ("POST", "/auth/logout"),
}
MISSING = "987654321987"
LONG = "a" * 5000
JUNK = ["", "x", "-1", "0", "nan", "inf", "1e309", "9" * 40, "<script>", "' OR 1=1 --", "../..", "\x00", "א" * 300, LONG]
# Values a handler accepts, to get past the first check and into the rest of it.
PLAUSIBLE = ["1", "2025-01-01", "2099-12-31", "long_term", "USD", "yahoo", "999999999999"]
# Fields of the handlers that read request.form() themselves; typed Form() fields are read from the app.
FREE_FIELDS = [
    "acc_1", "acc_x", "acc_" + MISSING, "choice", "savings_amount", "alloc_long_term", "alloc_short_term", "alloc_emergency",
    "next", "confirmed", "withdraw_amount", "withdraw_bucket", "withdraw_note", "withdraw_remove", "notes", "done",
    "fund_id", "units", "item_x", "bucket", "symbol_0", "name_0", "units_0", "invested_0", "target_0", "bought_0",
    "remove", "kind", "place", "symbol", "goal_car", "name_car", "year_car", "amount_car", "emergency",
    "monthly_expenses", "understood", "drop", "stocks", "bonds", "cash", "has_bank", "balance_bank", "bank_bucket",
    "has_pension", "symbol_pension", "deposit_pension", "broker", "owner", "take_ABC", "bucket_ABC", "units_ABC",
    "cash_take", "cash_amount", "cash_bucket", "language", "code", "rawId",
]
QUERY_KEYS = ["range", "age", "rate", "monthly", "pension_monthly", "id", "amount", "portfolio", "step", "view", "g", "by",
              "include_pension", "income", "error", "_err", "saved", "recorded", "riseup", "code", "held_at", "q",
              "bucket", "field", "nodate", "reauth", "note", "imported", "unpriced", "moved", "fire_saved"]
LEAKS = re.compile(r"Traceback|File \"|sqlite|OperationalError|IntegrityError|no such (column|table)|constraint failed|"
                   r"SELECT \w.* FROM|INSERT INTO|/home/|site-packages|/tmp/")


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    """No price site, RiseUp or ntfy, whatever junk a route is given."""
    def down(*a, **k):
        raise sources.SourceError("offline")

    def no_riseup(*a, **k):
        raise riseup.RiseUpError(riseup.UNREACHABLE)

    def no_network(*a, **k):
        raise OSError("offline")

    monkeypatch.setattr(sources, "_fetch", down)
    monkeypatch.setattr(riseup, "fetch", no_riseup)
    monkeypatch.setattr(alerts, "ping", lambda *a, **k: None)
    monkeypatch.setattr(urllib.request, "urlopen", no_network)


def routes(app) -> list[tuple[str, str, APIRoute]]:
    """(method, path, route) for every route, those of included routers too."""
    def walk(items):
        for r in items:
            if hasattr(r, "original_router"):
                yield from walk(r.original_router.routes)
            else:
                yield r
    out = []
    for r in walk(app.routes):
        if isinstance(r, APIRoute):
            out += [(m, r.path, r) for m in r.methods]
        else:
            assert r.path == "/static", f"a route of a new kind, not covered here: {r}"
    return out


def fill(path: str, values: dict) -> str:
    return re.sub(r"{(\w+)}", lambda m: str(values.get(m[1], MISSING)), path)


def absent() -> dict:
    return {"month": "1999-01", "year": "1999", "key": "nothing", "step": "nothing", "institution": "Nobody"}


@pytest.fixture
def demo(client, monkeypatch):
    """Demo data plus one of everything a path can name. -> (client, {path parameter: an existing value})"""
    client.db.execute("DELETE FROM users")
    client.db.commit()
    seed_demo.seed(client.db)
    user = dict(client.db.execute("SELECT id, name FROM users ORDER BY id LIMIT 1").fetchone() or {})
    if not user:
        client.db.execute("INSERT INTO users (id, name, created_at) VALUES (1, 'Alex', 'x')")
        client.db.commit()
        user = {"id": 1, "name": "Alex"}
    client.users["Alex"].clear()
    client.users["Alex"].update(user)
    month = logic.current_month()
    assert client.post(f"/session/{month}/plan", data={"savings_amount": "3000"}).status_code == 200
    client.approve(month)
    account = client.db.execute("SELECT id, institution FROM accounts WHERE active = 1 ORDER BY id LIMIT 1").fetchone()
    client.db.execute("INSERT INTO holdings (id, account_id, name) VALUES (7, ?, 'Demo part')", (account["id"],))
    client.db.execute("INSERT INTO credentials (id, user_id, credential_id, public_key, created_at) "
                      "VALUES (5, ?, x'01', x'02', 'x'), (6, ?, x'03', x'04', 'x')", (user["id"], user["id"]))
    client.db.commit()
    monkeypatch.setattr(auth, "fresh_sign_in", lambda request: True)
    monkeypatch.setattr(auth, "current_passkey", lambda request: 6)
    ids = {"month": month, "year": "2025", "key": "long_term", "step": "goals", "institution": account["institution"] or "Other",
           "account_id": account["id"], "holding_id": 7, "passkey_id": 5, "member_id": user["id"],
           "transfer_id": client.db.execute("SELECT id FROM transfers LIMIT 1").fetchone()[0]}
    return client, ids


# ---- a. who may call what -----------------------------------------------------

def test_only_the_listed_routes_are_public(client):
    client.app.dependency_overrides.clear()
    found = routes(client.app)
    assert PUBLIC <= {(m, p) for m, p, _ in found}, "a public route was removed: shorten the list"
    open_to_all = []
    for method, path, _ in found:
        if (method, path) in PUBLIC:
            continue
        url = fill(path, {"month": logic.current_month(), "year": 2025, "key": "long_term", "step": "goals"})
        r = client.request(method, url, follow_redirects=False)
        if not (r.status_code in (401, 403) or (r.status_code == 303 and r.headers["location"] == "/login")):
            open_to_all.append((method, path, r.status_code))
    assert not open_to_all


# ---- b. origin and host -------------------------------------------------------

def test_every_route_checks_the_host_and_every_change_checks_the_origin(client):
    wrong = []
    for method, path, _ in routes(client.app):
        url = fill(path, {})
        r = client.request(method, url, headers={"Host": "evil.example"}, follow_redirects=False)
        if r.status_code != 421:
            wrong.append((method, path, "host", r.status_code))
        if method == "GET":
            continue
        for origin in (None, "https://evil.example", "null", "http://testserver.evil.example"):
            client.headers.pop("Origin", None)
            r = client.request(method, url, headers={"Origin": origin} if origin else {}, follow_redirects=False)
            client.headers["Origin"] = "http://testserver"
            if r.status_code != 403:
                wrong.append((method, path, origin, r.status_code))
    assert not wrong


# ---- c. forms -------------------------------------------------------------------

# Open bugs, each with its own xfail test below; take a route out when it is fixed.
LEAVES_A_WRITE_OPEN: set[str] = set()
CRASHES: set[str] = set()


def test_no_form_crashes_leaks_or_leaves_a_write_open(demo):
    client, ids = demo
    from fastapi.testclient import TestClient
    crash_is_500 = TestClient(client.app, headers={"Origin": "http://testserver"}, raise_server_exceptions=False)
    other = sqlite3.connect(db.db_path(), timeout=0)

    def write_is_open() -> bool:
        try:
            other.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError:
            return True
        other.rollback()
        return False

    posts = [(p, r) for m, p, r in routes(client.app) if m != "GET"]
    bad = []
    for path, route in posts:
        fields = FREE_FIELDS + [f.alias for f in route.dependant.body_params]
        forms = [None, *({f: v for f in fields} for v in JUNK + PLAUSIBLE)]
        for values in ({**ids, **{k: MISSING for k in ids}, **absent()}, ids):
            for data in forms:
                url = fill(path, values)
                r = crash_is_500.post(url, data=data, follow_redirects=False)
                sent = None if data is None else next(iter(data.values()))[:20]
                if r.status_code not in (200, 303) and not 400 <= r.status_code < 500 and not (path in CRASHES and r.status_code == 500):
                    bad.append((path, url, sent, r.status_code))
                elif r.headers.get("content-type", "").startswith(("text", "application/json")) and LEAKS.search(r.text):
                    bad.append((path, url, sent, "leak: " + LEAKS.search(r.text)[0]))
                if write_is_open() and path not in LEAVES_A_WRITE_OPEN:
                    bad.append((path, url, sent, "write left open"))
                if path in LEAVES_A_WRITE_OPEN:  # any committed request closes it
                    crash_is_500.post("/settings/language", data={"language": "en"})
        for body in (b"", b"junk", b"[]", b'{"rawId": 1}', b"\xff\xfe"):
            r = crash_is_500.post(fill(path, ids), content=body, headers={"Content-Type": "application/json"},
                                  follow_redirects=False)
            if (r.status_code >= 500 and path not in CRASHES) or LEAKS.search(r.text if r.headers.get("content-type", "").startswith("text") else ""):
                bad.append((path, body, r.status_code))
    other.close()
    assert not bad, f"{len(bad)} bad answers, one per route: {list({b[0]: b for b in bad}.values())}"


@pytest.mark.parametrize("body", [b"junk", b"[]", b'{"code": "\\ud800"}'])
def test_a_bad_register_request_is_refused(client, body):
    from fastapi.testclient import TestClient
    tc = TestClient(client.app, headers={"Origin": "http://testserver"}, raise_server_exceptions=False)
    assert 400 <= tc.post("/auth/register/options", content=body).status_code < 500


def test_ticking_a_transfer_into_a_missing_fund_is_refused(demo):
    from fastapi.testclient import TestClient
    client, ids = demo
    tc = TestClient(client.app, headers={"Origin": "http://testserver"}, raise_server_exceptions=False)
    r = tc.post(f"/transfers/{ids['transfer_id']}", data={"done": "1", "fund_id": "1"}, follow_redirects=False)
    assert r.status_code == 303 and "error=That+fund+doesn" in r.headers["location"]


def test_junk_files_are_refused_politely(demo):
    client, _ = demo
    for broker in ("psagot", "excellence", "x", ""):
        for content in (b"junk", b"PK\x03\x04junk", b"\0" * 100):
            r = client.post("/accounts/import", data={"broker": broker},
                            files={"transactions": ("a.xlsx", content), "holdings": ("b.xlsx", content)})
            assert r.status_code == 200 and not LEAKS.search(r.text), (broker, content)


def test_saving_the_year_checklist_leaves_no_write_open(client):
    client.post("/year/2025/checklist", data={"item_x": "on"})
    other = sqlite3.connect(db.db_path(), timeout=0)
    try:
        other.execute("BEGIN IMMEDIATE")
    finally:
        other.close()


def test_csv_download_works_after_saving_the_year_checklist(client, monkeypatch):
    monkeypatch.setattr(auth, "fresh_sign_in", lambda request: True)
    monkeypatch.setattr(auth, "current_passkey", lambda request: 1)
    client.post("/year/2025/checklist", data={"item_x": "on"})
    assert client.post("/settings/export/csv").status_code == 200


# ---- d. pages -------------------------------------------------------------------

def bad_pages(client, ids, allowed, query=None):
    from fastapi.testclient import TestClient
    crash_is_500 = TestClient(client.app, raise_server_exceptions=False)
    bad = []
    for method, path, _ in routes(client.app):
        if method != "GET":
            continue
        r = crash_is_500.get(fill(path, ids), params=query, follow_redirects=False)
        if not allowed(path, r.status_code) or LEAKS.search(r.text):
            bad.append((path, r.status_code))
    return bad


def test_every_page_renders_on_an_empty_app(client):
    ids = {"month": logic.current_month(), "year": 2025, "key": "long_term", "step": "goals", "institution": "Nobody"}
    assert not bad_pages(client, ids, lambda path, code: code in (200, 303) or (code == 404 and "_id}" in path))


def test_every_page_renders_on_demo_data(demo):
    client, ids = demo
    assert not bad_pages(client, ids, lambda path, code: code in (200, 303))


@pytest.mark.parametrize("value", ["abc", "nan", "inf", "-1", "1e309", "9" * 40, "' OR 1=1 --", LONG])
def test_no_page_crashes_on_junk_in_the_address(demo, value):
    client, ids = demo
    fine = lambda path, code: code < 500
    assert not bad_pages(client, ids, fine, {k: value[:1000] for k in QUERY_KEYS})  # all 34 at once must fit one URL
    for step in ("balances", "amount", "split", "buy", "approve"):
        page = client.get(f"/session/{ids['month']}", params={"step": step, "error": value, "riseup": value})
        assert page.status_code == 200
    junk_path = {k: value.replace("/", "") for k in ids}
    assert not bad_pages(client, junk_path, fine)


# ---- e. pressing a button twice -------------------------------------------------

def count(client, table):
    return client.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def test_approving_twice_approves_once(client):
    month = logic.current_month()
    client.post(f"/session/{month}/plan", data={"savings_amount": "3000"})
    client.approve(month)
    once = count(client, "approvals"), count(client, "transfers")
    assert client.approve(month).status_code == 200
    assert (count(client, "approvals"), count(client, "transfers")) == once == (1, once[1])


def test_saving_a_withdrawal_twice_keeps_one(client):
    month = logic.current_month()
    for _ in range(2):
        client.post(f"/session/{month}/plan",
                    data={"savings_amount": "3000", "withdraw_amount": "500", "withdraw_bucket": "emergency"})
    assert count(client, "withdrawals") == 1


def test_confirming_a_broker_import_twice_saves_once(client, monkeypatch):
    psagot_upload(client, monkeypatch, lambda s: ("USD", [("2025-05-01", 200.0)]))
    data = {"take_ABC": "on", "units_ABC": "10"}
    client.post("/accounts/import/confirm", data=data)
    once = [count(client, t) for t in ("accounts", "trades", "snapshots")]
    r = client.post("/accounts/import/confirm", data=data, follow_redirects=False)
    assert r.headers["location"] == "/accounts/import"
    assert [count(client, t) for t in ("accounts", "trades", "snapshots")] == once and once[0] == 1
