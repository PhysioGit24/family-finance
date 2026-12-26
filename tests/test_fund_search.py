import pytest

from app import funds_list, sources

real_fetch = sources.fetch_tase_list  # conftest replaces it with a failing one

HE = [
    {"Id": 1183441, "Name": "אינבסקו.חוץS&P500EW.UCITS", "Smb": "INV", "Type": 1, "SubTypeDesc": "קרן חוץ", "ISIN": "IE00B3YCGJ38"},
    {"Id": 5100, "Name": "קסם מחקה ת\"א 125", "Smb": "KSM", "Type": 1, "SubTypeDesc": "קרן סל"},
    {"Id": 604611, "Name": "לאומי", "Smb": "LUMI", "Type": 1, "SubTypeDesc": "מניות"},
    {"Id": 5000, "Name": "מגדל כספית", "Smb": None, "Type": 4, "SubTypeDesc": "קרנות נאמנות"},
    {"Id": 7, "Name": "אג\"ח", "Smb": "BND", "Type": 1, "SubTypeDesc": "אג\"ח ממשלתי"},
    {"Id": 8, "Name": "מדד", "Smb": "IDX", "Type": 2, "SubTypeDesc": "מדדים"},
]
EN = [{"Id": 1183441, "Name": "Invesco S&P500 EW UCITS"}, {"Id": 604611, "Name": "Leumi"}]


def test_parse_keeps_and_classifies():
    rows = {r["number"]: r for r in sources.parse_tase_list(HE, EN)}
    assert {n: r["kind"] for n, r in rows.items()} == {
        "1183441": "etf", "5100": "etf", "604611": "stock", "5000": "fund"}
    assert rows["1183441"]["name_en"] == "Invesco S&P500 EW UCITS"
    assert rows["1183441"]["isin"] == "IE00B3YCGJ38" and rows["5100"]["isin"] == ""
    assert rows["5000"]["name_en"] == "" and rows["5000"]["symbol"] == ""
    assert rows["604611"]["name_he"] == "לאומי" and rows["604611"]["symbol"] == "LUMI"


def test_fetch_asks_both_languages(monkeypatch):
    urls = []
    monkeypatch.setattr(sources, "_get_json", lambda url, headers=None, body=None: urls.append(url) or (HE if "lang=0" in url else EN))
    assert len(real_fetch()) == 4
    assert sorted(u[-6:] for u in urls) == ["lang=0", "lang=1"]


def test_normalise():
    assert funds_list.normalise("S&P 500-EW") == "sp500ew"
    assert funds_list.normalise("אינבסקו.חוץ") == "אינבסקוחוץ"


@pytest.fixture
def loaded(conn):
    funds_list.refresh(conn, sources.parse_tase_list(HE, EN))
    return conn


def test_refresh_replaces_and_empty_keeps(conn):
    assert funds_list.refresh(conn, sources.parse_tase_list(HE, EN)) == 4
    assert funds_list.refresh(conn, []) == 0
    assert conn.execute("SELECT COUNT(*) FROM fund_list").fetchone()[0] == 4
    assert funds_list.refresh(conn, [_row("9", "x")]) == 0  # under half the stored list: a cut-off answer
    assert conn.execute("SELECT COUNT(*) FROM fund_list").fetchone()[0] == 4
    funds_list.refresh(conn, [_row("8", "y"), _row("9", "x")])
    assert [r[0] for r in conn.execute("SELECT number FROM fund_list ORDER BY number")] == ["8", "9"]


def numbers(conn, q, **kw):
    return [r["number"] if "number" in r else None for r in funds_list.search(conn, q, **kw)]


def test_search_hebrew_partial(loaded):
    assert numbers(loaded, "אינבסקו") == ["1183441"]


def test_search_english_space_and_ampersand(loaded):
    assert numbers(loaded, "s&p 500") == ["1183441"]
    assert numbers(loaded, "INVESCO") == ["1183441"]


def test_search_number_prefix_first(loaded):
    assert numbers(loaded, "5000")[0] == "5000"
    assert numbers(loaded, "118") == ["1183441"]


def test_search_one_char_and_wildcards(loaded):
    assert numbers(loaded, "a") == []
    assert numbers(loaded, "%%") == []
    assert numbers(loaded, "_x") == []


def test_search_limit_and_order(loaded):
    assert len(numbers(loaded, "קס", limit=1)) == 1
    assert numbers(loaded, "ל")  == []  # one char
    assert numbers(loaded, "לאומי") == ["604611"]


def test_search_endpoint_needs_sign_in(tmp_path, monkeypatch):
    monkeypatch.setenv("FD_DB_PATH", str(tmp_path / "x.db"))
    from fastapi.testclient import TestClient
    from app import main
    r = TestClient(main.create_app(), follow_redirects=False).get("/funds/search?q=abc")
    assert r.status_code == 303 and r.headers["location"] == "/login"


def test_search_endpoint_returns_matches(client):
    funds_list.refresh(client.db, sources.parse_tase_list(HE, EN))
    r = client.get("/funds/search", params={"q": "s&p 500"})
    assert [m["number"] for m in r.json()] == ["1183441"]


def test_search_endpoint_with_empty_list_and_failing_fetch(client, monkeypatch, capsys):
    def down():
        raise sources.SourceError("down")
    monkeypatch.setattr(sources, "fetch_tase_list", down)
    r = client.get("/funds/search", params={"q": "abc"})
    assert r.status_code == 200 and r.json() == []
    assert "down" in capsys.readouterr().err


def test_search_endpoint_fills_an_empty_list_once(client, monkeypatch):
    monkeypatch.setattr(sources, "fetch_tase_list", lambda: sources.parse_tase_list(HE, EN))
    assert [m["number"] for m in client.get("/funds/search", params={"q": "קסם"}).json()] == ["5100"]


def test_daily_survives_a_failing_tase_list(conn, monkeypatch):
    from app import jobs
    def down():
        raise sources.SourceError("down")
    monkeypatch.setattr(sources, "fetch_tase_list", down)
    monkeypatch.setattr(sources, "fetch_fx", lambda: [])
    jobs.daily(conn)
    err = conn.execute("SELECT last_error FROM source_status WHERE source = 'TASE fund list'").fetchone()
    assert err["last_error"] == "down"


def test_parse_is_forgiving_about_shapes():
    rows = sources.parse_tase_list(
        [{"Id": 1, "Name": "a", "Type": "4"}, {"Name": "no id", "Type": 4}, {"Id": 2, "Type": 4},
         {"Id": 3, "Name": "b", "Type": "x"}], [{"Name": "no id"}])
    assert [r["number"] for r in rows] == ["1"]
    with pytest.raises(sources.SourceError):
        sources.parse_tase_list({"error": 1}, [])


def test_search_does_not_refetch_every_keystroke(client, monkeypatch):
    calls = []
    def odd():
        calls.append(1)
        raise TypeError("unexpected shape")
    monkeypatch.setattr(sources, "fetch_tase_list", odd)
    for q in ("ab", "abc", "abcd"):
        r = client.get("/funds/search", params={"q": q})
        assert r.status_code == 200 and r.json() == []
    assert len(calls) == 1


def test_daily_survives_any_error_and_flags_an_empty_list(conn, monkeypatch):
    from app import jobs
    monkeypatch.setattr(sources, "fetch_fx", lambda: [])
    for fetch, text in ((lambda: 1 / 0, "division"), (lambda: [], "empty")):
        monkeypatch.setattr(sources, "fetch_tase_list", fetch)
        jobs.daily(conn)
        assert text in conn.execute("SELECT last_error FROM source_status WHERE source = 'TASE fund list'").fetchone()[0]


def test_old_manager_names_find_current_funds(conn):
    rows = sources.parse_tase_list(HE + [{"Id": 6000, "Name": "אי.בי.אי מחקה נאסד\"ק", "Smb": None, "Type": 4}], EN)
    funds_list.refresh(conn, rows)
    assert sorted(numbers(conn, "פסגות")) == ["5100", "6000"]
    assert sorted(numbers(conn, "psagot")) == ["5100", "6000"]
    assert numbers(conn, "אקסלנס") == ["5100"]
    assert numbers(conn, "excellence") == ["5100"]


def test_short_named_plain_fund_comes_before_long_leveraged_ones(conn):
    rows = [{"number": str(100 + i), "name_he": f"מאגר מינוף S&P500 מונפית כפולה סדרה {i}", "name_en": "", "symbol": "", "kind": "etf"}
            for i in range(30)]
    rows.append({"number": "5124482", "name_he": "קסם SP500 KTF", "name_en": "KSM S&P 500", "symbol": "", "kind": "etf"})
    funds_list.refresh(conn, rows)
    found = numbers(conn, "s&p500")
    assert found[0] == "5124482" and len(found) == 31


def test_short_words_match_word_starts_not_across_words(conn):
    def row(n, he, en=""):
        return {"number": n, "name_he": he, "name_en": en, "symbol": "", "kind": "fund"}
    funds_list.refresh(conn, [row("1", "MORE BONDS PLUS"), row("2", "Gse Spot"), row("3", "S&P 500 index"),
                              row("4", "קסם SP500 KTF"), row("5", "אינבסקו.חוץS&P500EW")])
    funds_list.refresh(conn, [row("1", "MORE BONDS PLUS"), row("2", "Gse Spot"), row("3", "S&P 500 index"),
                              row("4", "קסם SP500 KTF"), row("5", "אינבסקו.חוץS&P500EW"), row("6", "אינבסקו", "INV.FRFS&P 500")])
    assert sorted(numbers(conn, "S&P")) == ["2", "3", "4", "5", "6"]  # 2: "Spot" starts with sp; 5 and 6 hold "s&p" as typed
    assert sorted(numbers(conn, "s&p 500")) == ["3", "4", "5", "6"]
    assert "1" not in numbers(conn, "S&P")  # "bondsplus" is a cross-word match
    assert sorted(numbers(conn, "s&p500")) == ["3", "4", "5", "6"]


def test_default_limit_is_fifty(conn):
    funds_list.refresh(conn, [{"number": str(1000 + i), "name_he": f"קרן {i}", "name_en": "", "symbol": "", "kind": "fund"} for i in range(60)])
    assert len(numbers(conn, "קרן")) == 50

def test_isin_is_stored_and_added_to_an_old_table(conn):
    funds_list.refresh(conn, sources.parse_tase_list(HE, EN))
    assert conn.execute("SELECT isin FROM fund_list WHERE number = '1183441'").fetchone()[0] == "IE00B3YCGJ38"
    conn.execute("DROP TABLE fund_list")
    conn.execute("CREATE TABLE fund_list (number TEXT PRIMARY KEY, name_he TEXT, name_en TEXT, symbol TEXT, kind TEXT, search TEXT)")
    from app import db
    db.init(conn)
    assert "isin" in {r[1] for r in conn.execute("PRAGMA table_info(fund_list)")}


def test_parse_maya_fees():
    assert sources.parse_maya_fees({"managementFee": 0.7, "trusteeFee": 0.02, "variableFee": 0.0, "classification": {"major": 'מניות בחו"ל'}}) == (pytest.approx(0.72), True)
    assert sources.parse_maya_fees({"managementFee": 0.0, "trusteeFee": 0.02, "variableFee": None}) == (0.02, False)
    with pytest.raises(sources.SourceError):
        sources.parse_maya_fees({"name": "x"})
    for bad in (-1, float("nan"), 25):
        with pytest.raises(sources.SourceError):
            sources.parse_maya_fees({"managementFee": bad})



def test_fee_batch_skips_fresh_rows_and_survives_a_failure(conn, monkeypatch):
    rows = [{"number": n, "name_he": f"קרן {n}", "name_en": "", "symbol": "", "kind": "fund", "isin": i}
            for n, i in (("1", "IL01"), ("2", "IL02"), ("3", "IL03"), ("4", "IE04"), ("5", "IL05"))]
    funds_list.refresh(conn, rows)
    conn.execute("INSERT INTO fund_fees VALUES ('1', 0.5, 0, date('now'))")  # fresh
    conn.execute("INSERT INTO fund_fees VALUES ('5', 0.5, 0, date('now', '-40 days'))")  # stale
    asked = []

    def fake(number, kind):
        asked.append(number)
        if number == "2":
            raise sources.SourceError("down")
        return 0.72, True

    monkeypatch.setattr(sources, "fetch_maya_fees", fake)
    assert funds_list.refresh_fees(conn, pause=0) == 2
    assert sorted(asked) == ["2", "3", "5"]  # fresh and IE skipped
    assert conn.execute("SELECT fee, abroad FROM fund_fees WHERE number = '3'").fetchone()[:] == (0.72, 1.0)
    assert conn.execute("SELECT fee FROM fund_fees WHERE number = '2'").fetchone()[0] is None  # failed try recorded
    assert conn.execute("SELECT 1 FROM fund_fees WHERE number = '4'").fetchone() is None
    # next run: the failed fund is not retried today
    funds_list.refresh(conn, rows + [_row("9", "קרן", isin="IL09")])
    asked.clear()
    assert funds_list.refresh_fees(conn, limit=1, pause=0) == 1 and asked == ["9"]


def _fund_fees(conn, count, monkeypatch, down):
    """`count` funds checked 40 days ago with a known fee; numbers in `down` fail."""
    funds_list.refresh(conn, [_row(str(n), "קרן", isin=f"IL{n}") for n in range(10, 10 + count)])
    conn.executemany("INSERT INTO fund_fees VALUES (?, 0.5, 1, date('now', ?))",
                     [(str(n), f"-{100 - n} days") for n in range(10, 10 + count)])
    asked = []

    def fake(number, kind):
        asked.append(number)
        if number in down:
            raise sources.SourceError("down")
        return 0.72, 0.0

    monkeypatch.setattr(sources, "fetch_maya_fees", fake)
    return asked


def _stored(conn, number):
    return conn.execute("SELECT fee, abroad, checked = date('now') FROM fund_fees WHERE number = ?", (number,)).fetchone()[:]


def test_a_failed_fee_check_keeps_the_known_fee(conn, monkeypatch):
    _fund_fees(conn, 3, monkeypatch, {"10", "12"})
    assert funds_list.refresh_fees(conn, pause=0) == 1
    assert _stored(conn, "10") == (0.5, 1.0, 1) and _stored(conn, "12") == (0.5, 1.0, 1)  # marked, so not first again
    assert _stored(conn, "11") == (0.72, 0.0, 1)


def test_fee_batch_stops_when_maya_is_down(conn, monkeypatch):
    asked = _fund_fees(conn, 20, monkeypatch, {str(n) for n in range(10, 30)})
    assert funds_list.refresh_fees(conn, pause=0) == 0
    assert len(asked) == 5
    assert [_stored(conn, n) for n in asked] == [(0.5, 1.0, 0)] * 5  # asked again tomorrow


def test_funds_that_always_fail_do_not_block_the_older_fees(conn, monkeypatch):
    funds_list.refresh(conn, [_row(str(n), "קרן", isin=f"IL{n}") for n in range(10, 16)])
    conn.execute("INSERT INTO fund_fees VALUES ('15', 0.5, 1, date('now', '-40 days'))")

    def fake(number, kind):
        if number != "15":  # five funds never checked, and never answered for
            raise sources.SourceError("down")
        return 0.72, 0.0

    monkeypatch.setattr(sources, "fetch_maya_fees", fake)
    for _ in range(20):
        funds_list.refresh_fees(conn, pause=0)
    assert _stored(conn, "15") == (0.72, 0.0, 1)


def _row(number, name, kind="fund", isin="", en=""):
    return {"number": number, "name_he": name, "name_en": en, "symbol": "", "kind": kind, "isin": isin}


def test_search_ranks_by_cost(conn):
    funds_list.refresh(conn, [
        _row("11", "קרן יקרה", isin="IL01"), _row("12", "קרן זולה", isin="IL02"), _row("13", "קרן לא ידועה", isin="IL03"),
        _row("14", "קרן אירית", "etf", "IE00B3YCGJ38"), _row("15", "קרן מניה", "stock"), _row("1", "קרן מספר"),
    ])
    conn.execute("INSERT INTO fund_fees VALUES ('11', 1.5, 1, date('now')), ('12', 0.3, 0, date('now'))")
    assert numbers(conn, "קרן", limit=3) == ["14", "12", "11"]  # cost sorts before the limit
    r = numbers(conn, "קרן")
    assert r[:3] == ["14", "12", "11"] and r[-1] == "15" and set(r[3:]) == {"1", "13", "15"}
    assert numbers(conn, "11")[0] == "11" and numbers(conn, "12")[0] == "12"
    assert set(funds_list.search(conn, "קרן")[0]) == {"number", "name_he", "name_en", "kind"}


def test_parse_maya_fees_abroad_comes_from_classification():
    base = {"managementFee": 0.1, "trusteeFee": 0, "variableFee": 0, "isInternational": False}
    abroad = lambda d: sources.parse_maya_fees(d)[1]
    assert abroad({**base, "classification": {"major": 'מניות בחו"ל'}}) == 1.0
    assert abroad({**base, "classification": {"major": "אחר"}}) == 1.0
    assert abroad({**base, "classification": {"major": "מניות בארץ"}}) == 0.0
    assert abroad(base) == 0.0


def test_two_letter_search_is_fast_on_a_full_list(conn):
    import time
    funds_list.refresh(conn, [_row(str(1000 + i), f"קרן נאמנות {i}", "fund" if i % 5 else "stock", f"IL{i:04d}", f"Fund {i}") for i in range(2500)])
    conn.execute("INSERT INTO fund_fees SELECT number, 0.5, 1.0, date('now') FROM fund_list WHERE kind = 'fund'")
    t = time.perf_counter()
    assert len(funds_list.search(conn, "קר")) == 50
    print("search seconds", time.perf_counter() - t)
    assert time.perf_counter() - t < 2
