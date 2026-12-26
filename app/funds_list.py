"""TASE funds, ETFs and stocks stored locally, searched by name or number."""
import re
import sys
import time

from . import fund_cost, sources
from .db import now, transaction


# Managers renamed or bought out, so people still search by the old name:
# IBI took over Psagot's passive funds (2024); Excellence became Phoenix/KSM, and Phoenix took Psagot's active funds (2023).
ALIASES = (
    (("אי.בי.אי", "I.B.I"), "פסגות psagot"),
    (("הפניקס", "קסם", "FNX", "KSM"), "אקסלנס excellence פסגות psagot"),
)


def _old_names(r: dict) -> str:
    text = r["name_he"] + " " + r["name_en"]
    return " ".join(old for words, old in ALIASES if any(w in text for w in words))


_DROP, _BETWEEN = re.compile(r"[^\w\s.()/\-]|_"), re.compile(r"[\s.()/\-]+")


def normalise(text: str) -> str:
    return "".join(c for c in text.lower() if c.isalnum())


def _key(r: dict) -> str:
    """Normalised words with single spaces, then ' | ' and the lowercased raw names (see search)."""
    text = " ".join([r["name_he"], r["name_en"], r["number"], r["symbol"], _old_names(r)])
    spaced = _BETWEEN.sub(" ", _DROP.sub("", text).lower()).strip()  # the whole text at once: thousands of rows, on phones too
    return f"{spaced} | {(r['name_he'] + ' ' + r['name_en'] + ' ' + r['symbol']).lower()}"


def refresh(conn, rows=None) -> int:
    """Replace the stored list and return how many. An empty fetch, or one under half the stored
    count (cut-off response), keeps the old one."""
    rows = sources.fetch_tase_list() if rows is None else rows
    stored = conn.execute("SELECT COUNT(*) FROM fund_list").fetchone()[0]
    # shortcut: a list that really halves is refused until its rows are cleared by hand
    if not rows or len(rows) * 2 < stored:
        return 0
    with transaction(conn):
        conn.execute("DELETE FROM fund_list")
        conn.executemany(
            "INSERT OR REPLACE INTO fund_list VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [(r["number"], r["name_he"], r["name_en"], r["symbol"], r["kind"], _key(r), r.get("isin", ""), r.get("symbol_en", "")) for r in rows])
    return len(rows)


def search(conn, q: str, limit: int = 50) -> list[dict]:
    where, args, key = match(q)
    if not where:
        return []
    rows = conn.execute(
        f"SELECT l.number, l.name_he, l.name_en, l.kind, l.isin, f.fee, f.abroad FROM fund_list l "
        f"LEFT JOIN fund_fees f ON f.number = l.number WHERE {where} ORDER BY l.number = ? DESC, "
        "l.number LIKE ? DESC, l.kind = 'stock', LENGTH(l.name_he), l.name_he",
        args + [key, key + "%"]).fetchall()

    def rank(r):  # exact number, then known cost cheapest first, then today's order (sort is stable)
        c = fund_cost.cost(r["isin"], r["fee"], r["abroad"] or 0)
        return (r["number"] != key, c is None, c or 0)

    rows.sort(key=rank)
    return [{k: r[k] for k in ("number", "name_he", "name_en", "kind")} for r in rows[:limit]]


def match(q: str) -> tuple[str, list, str]:
    """-> (SQL condition on a `search` column, its arguments, the words joined); "" for a query too short."""
    typed = [t for t in q[:40].lower().split() if normalise(t)]
    words = [normalise(t) for t in typed]
    if sum(map(len, words)) < 2:
        return "", [], ""
    # A word of 3+ characters may sit anywhere, even across the spaces TASE leaves out of names;
    # a shorter one must start a word ("sp" must not match "bonds plus"), or be typed as-is inside a name ("s&p").
    spaced = "substr(search, 1, instr(search, ' | ') - 1)"
    raw = "substr(search, instr(search, ' | ') + 3)"
    where, args = [], []
    for t, w in zip(typed, words):
        if len(w) >= 3:
            where.append(f"REPLACE({spaced}, ' ', '') LIKE ?")
            args.append(f"%{w}%")
        else:
            where.append(f"((' ' || {spaced}) LIKE ? OR instr({raw}, ?) > 0)")
            args += [f"% {w}%", t]
    return " AND ".join(where), args, "".join(words)


def refresh_fees(conn, limit: int = 400, pause: float = 0.3) -> int:
    """Yearly fees from Maya for Israeli-listed funds and ETFs not checked in 30 days, in random order."""
    due = conn.execute(
        "SELECT l.number, l.kind, f.fee, f.abroad FROM fund_list l LEFT JOIN fund_fees f ON f.number = l.number "
        "WHERE l.isin LIKE 'IL%' AND l.kind IN ('fund', 'etf') AND (f.checked IS NULL OR f.checked < date('now', '-30 days')) "
        # Random: funds that always fail must not sit together at the front and end every batch
        "ORDER BY RANDOM() LIMIT ?", (limit,)).fetchall()
    done = 0
    failed: list[tuple] = []  # the current run of failures: recorded only if Maya answers again or the batch ends
    for i, (number, kind, old_fee, old_abroad) in enumerate(due):
        if i:
            time.sleep(pause)
        try:
            fee, abroad = sources.fetch_maya_fees(number, kind)
        except Exception as exc:  # one bad fund doesn't stop the batch; record the try so it isn't retried first every run
            print(f"Maya fees {number} failed: {exc}", file=sys.stderr)
            failed.append((number, old_fee, old_abroad or 0, now()[:10]))
            if len(failed) == 5:  # Maya is down or hanging: leave these for tomorrow
                return done
            continue
        _store_fees(conn, failed + [(number, fee, abroad, now()[:10])])
        failed = []
        done += fee is not None
    _store_fees(conn, failed)
    return done


def _store_fees(conn, rows: list[tuple]) -> None:
    with transaction(conn):
        conn.executemany("INSERT OR REPLACE INTO fund_fees VALUES (?, ?, ?, ?)", rows)
