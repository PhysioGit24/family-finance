"""Rehearse moving a database from the previous release to this one, and going back.

    python -m scripts.rehearse_upgrade --old-app DIR [--db FILE]

DIR holds the previous release's app/ (and scripts/, to build demo data when there is no --db).
FILE is only read: all work happens on copies in a temporary folder that is deleted at the end.
Nothing goes on the network.
"""
import argparse
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from pathlib import Path

from app.db import new_id

NEW = Path(__file__).resolve().parent.parent
MONEY = {"snapshots": "balance", "allocations": "amount", "withdrawals": "amount", "trades": "amount",
         "goals": "target_amount"}
# Empty values a start may fill in (app/db.py init, app/gains.py set_up).
BACKFILLED = {"tax_method", "exposure_market", "exposure_currency", "tracked_since", "tracked_units",
              "tracked_basis", "tracked_fx"}

# Runs inside either release: start the app, and with "render" open every GET page as the first user.
CHILD = r"""
import socket, sys
def offline(*a, **k):
    raise OSError("no network in a rehearsal")
socket.socket.connect = offline
socket.getaddrinfo = offline
from app import main
app = main.create_app()
if sys.argv[1] == "render":
    from fastapi.testclient import TestClient
    from fastapi.routing import APIRoute
    from app import db
    c = db.connect()
    user = dict(c.execute("SELECT id, name, language FROM users ORDER BY id LIMIT 1").fetchone())
    app.dependency_overrides[app.state.current_user] = lambda: user
    def column(sql):
        return [r[0] for r in c.execute(sql)]
    values = {
        "month": column("SELECT month FROM sessions"),
        "year": column("SELECT DISTINCT substr(month, 1, 4) FROM sessions"),
        "account_id": column("SELECT id FROM accounts WHERE active = 1"),
        "holding_id": column("SELECT id FROM holdings WHERE active = 1"),
        "institution": column("SELECT DISTINCT institution FROM accounts WHERE active = 1 AND institution != ''"),
        "key": list(db.BUCKETS),
    }
    tc = TestClient(app, raise_server_exceptions=False)
    bad = done = 0
    for route in app.routes:
        if not isinstance(route, APIRoute) or "GET" not in route.methods:
            continue
        name = (route.path.split("{")[1:] or [""])[0].split("}")[0]
        for value in values[name] if name else [""]:
            path = route.path.replace("{%s}" % name, str(value))
            status = tc.get(path).status_code
            done += 1
            # not every bucket has a goal page, nor every institution a broker page
            if status != 200 and not (status == 404 and name in ("key", "institution")):
                bad += 1
                print(f"  {status} {route.path}")
    print(f"  {done} pages opened, {bad} failed")
    sys.exit(1 if bad or not done else 0)
"""


def run(code: Path, db_file: Path, *args: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if not k.startswith("FD_")}
    env.update(FD_DB_PATH=str(db_file), FD_NO_AUTOAPP="1", FD_SECRET_KEY="rehearsal", FD_ORIGIN="http://testserver",
               FD_RP_ID="testserver", PYTHONPATH=str(code))
    return subprocess.run([sys.executable, *args], cwd=code, env=env, capture_output=True, text=True, timeout=300)


def must(result: subprocess.CompletedProcess, what: str) -> str:
    if result.returncode:
        sys.exit(f"FAILED: {what}\n{result.stdout[-2000:]}{result.stderr[-2000:]}")
    return result.stdout


def copy_db(source: Path, dest: Path) -> None:
    """SQLite's own backup, reading only: safe even while an app is writing to the source."""
    with closing(sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True)) as src, \
            closing(sqlite3.connect(dest)) as out:
        src.backup(out)
        out.execute("PRAGMA journal_mode = DELETE")


def snapshot(path: Path) -> dict:
    with closing(sqlite3.connect(path)) as c:
        c.row_factory = sqlite3.Row
        tables = {}
        for (table,) in c.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"):
            info = c.execute(f'PRAGMA table_info("{table}")').fetchall()
            key = [r["name"] for r in sorted(info, key=lambda r: r["pk"]) if r["pk"]]
            rows = {tuple(r[k] for k in key): dict(r) for r in c.execute(f'SELECT * FROM "{table}"')}
            tables[table] = {"columns": [r["name"] for r in info], "rows": rows}
        totals = {t: c.execute(f"SELECT COALESCE(SUM({col}), 0) FROM {t}").fetchone()[0]
                  for t, col in MONEY.items() if t in tables}
        if "sessions" in tables:
            totals["approved months"] = [r[0] for r in c.execute(
                "SELECT month FROM sessions WHERE status = 'approved' ORDER BY month")]
        return {"tables": tables, "totals": totals,
                "integrity": c.execute("PRAGMA integrity_check").fetchone()[0],
                "foreign_keys": len(c.execute("PRAGMA foreign_key_check").fetchall()),
                "version": c.execute("PRAGMA user_version").fetchone()[0]}


def _rescaled(table: str, column: str, old: dict, new: dict, listed: set) -> bool:
    return (table == "market_data" and column == "value" and old["source"] == "maya" and old["kind"] == "price"
            and bool(re.fullmatch(r"5\d{6}", old["symbol"])) and old["symbol"] not in listed
            and abs(new["value"] - old["value"] / 100) < 1e-9)


def _cost_rescaled(account: dict, value: int, before: dict, after: dict, listed: set) -> bool:
    """A cost worked out from the 100x prices (app/db.py _rescale_costs): all but the money really paid
    for ticked purchases is divided by 100."""
    symbol, shares, basis = account.get("symbol") or "", account.get("shares"), account.get("tracked_basis")
    if not (account.get("price_source") == "maya" and re.fullmatch(r"5\d{6}", symbol) and symbol not in listed
            and shares and basis is not None):
        return False
    prices = [(r["date"], r["value"]) for r in after["tables"]["market_data"]["rows"].values()
              if (r["source"], r["kind"], r["symbol"]) == ("maya", "price", symbol)]
    real, ticked = 0, 0
    for t in before["tables"].get("transfers", {"rows": {}})["rows"].values():
        applied = json.loads(t.get("applied") or "{}")
        if applied.get("account_id") == account["id"] and (applied.get("shares") or 0) > 0:
            real += applied.get("invested") or t["amount"]
            ticked += applied["shares"]
    loose, rest = shares - ticked, basis - real  # not ticked
    # Only a cost over 10 times what the units are worth came from a wrong price.
    worth = max(prices)[1] * 100 if prices else 0  # of one unit
    return (bool(worth) and (basis > 10 * shares * worth or loose > 0.01 and rest > 10 * loose * worth)
            and value == round(rest / 100 + real))


def compare(before: dict, after: dict) -> tuple[list[str], list[str]]:
    """-> (problems, expected differences). Values are never printed: a real database is private."""
    problems, expected = [], []
    if after["integrity"] != "ok":
        problems.append("integrity check failed")
    if after["foreign_keys"]:
        problems.append(f"{after['foreign_keys']} rows point at a row that isn't there")
    for name, total in before["totals"].items():
        if after["totals"].get(name) != total:
            problems.append(f"total changed: {name}")
    if after["version"] != before["version"]:
        expected.append(f"user_version {before['version']} -> {after['version']}")
    funds = before["tables"].get("fund_list", {"rows": {}})["rows"].values()
    listed = {r["number"] for r in funds if r["kind"] != "fund"}
    for table, old in before["tables"].items():
        new = after["tables"].get(table)
        if new is None:
            problems.append(f"table gone: {table}")
            continue
        if gone := set(old["columns"]) - set(new["columns"]):
            problems.append(f"columns gone from {table}: {', '.join(sorted(gone))}")
        counted: dict[str, int] = {}
        for key, row in old["rows"].items():
            if key not in new["rows"]:
                problems.append(f"row lost from {table}: {key}")
                continue
            for column, value in row.items():
                now = new["rows"][key].get(column)
                if column in gone or now == value:
                    continue
                if _rescaled(table, column, row, new["rows"][key], listed):
                    what = "mutual fund prices divided by 100"
                elif table == "accounts" and column == "tracked_basis" and _cost_rescaled(row, now, before, after, listed):
                    what = "costs worked out from those prices corrected"
                elif table == "accounts" and (column in BACKFILLED and value in (None, "")
                                              or column == "exposure_market" and (value, now) == ("global", "europe")):
                    what = f"accounts.{column} filled in"
                else:
                    problems.append(f"changed: {table} {key} {column}")
                    continue
                counted[what] = counted.get(what, 0) + 1
        expected += [f"{what}: {n}" for what, n in counted.items()]
        if added := set(new["rows"]) - set(old["rows"]):
            if table == "settings":
                expected.append("settings added: " + ", ".join(sorted(k[0] for k in added)))
            else:
                problems.append(f"{len(added)} rows added to {table}")
    for table in sorted(set(after["tables"]) - set(before["tables"])):
        expected.append(f"new table: {table}")
    return problems, expected


def add_cases(path: Path) -> None:
    """Made-up rows the old demo seed lacks, so the risky paths really run."""
    with closing(sqlite3.connect(path)) as c, c:
        c.create_function("new_id", 0, new_id)
        day, stamp = c.execute("SELECT date('now'), datetime('now')").fetchone()
        for number, kind, name in (("5123456", "fund", "Demo Mutual Fund"), ("5111111", "stock", "Demo Listed Stock")):
            c.execute("INSERT INTO fund_list (number, name_he, name_en, symbol, kind, search) VALUES (?, ?, ?, '', ?, ?)",
                      (number, name, name, kind, number))
            acc = c.execute("INSERT INTO accounts (id, name, symbol, bucket, institution, price_source, shares) "
                            "VALUES (new_id(), ?, ?, 'long_term', 'Example Broker', 'maya', 1000)", (name, number)).lastrowid
            # The old release read a fund's agorot as shekels: 150 here means 1.50.
            c.execute("INSERT INTO market_data VALUES ('maya', ?, ?, 'price', 150, 'ILS', ?)", (number, day, stamp))
            c.execute("INSERT INTO snapshots (id, account_id, date, balance, kind, created_at) VALUES (new_id(), ?, ?, "
                      "15000000, 'entered', ?)", (acc, day, stamp))
        c.execute("INSERT INTO trades (id, account_id, date, action, units, amount, created_at) "
                  "VALUES (new_id(), ?, ?, 'buy', 1000, 150000, ?)", (acc, day, stamp))
        draft = c.execute("INSERT INTO sessions (id, month, created_at) VALUES (new_id(), substr(?, 1, 7), ?)",
                          (day, stamp)).lastrowid
        c.execute("INSERT INTO withdrawals (id, session_id, bucket, amount, created_at) "
                  "VALUES (new_id(), ?, 'short_term', 50000, ?)",
                  (draft, stamp))
        c.execute("INSERT INTO riseup_connection VALUES (1, x'00', 'Demo One', ?)", (stamp,))


def rehearse(old: Path, given: Path | None, tmp: Path) -> list[str]:
    before_db = tmp / "before.db"
    if given:
        copy_db(given, before_db)
    else:
        built = tmp / "built.db"
        must(run(old, built, "-m", "scripts.seed_demo"), "the old release's demo seed")
        add_cases(built)
        must(run(old, built, "-c", CHILD, "start"), "the old release's start")
        copy_db(built, before_db)
    before = snapshot(before_db)
    print("Rows before: " + ", ".join(f"{t} {len(v['rows'])}" for t, v in sorted(before["tables"].items()) if v["rows"]))
    problems = []
    if before["integrity"] != "ok" or before["foreign_keys"]:
        problems.append("the database was already broken before the upgrade")

    upgraded = tmp / "upgraded.db"
    shutil.copyfile(before_db, upgraded)
    must(run(NEW, upgraded, "-c", CHILD, "start"), "the new release's first start")
    after = snapshot(upgraded)
    found, expected = compare(before, after)
    problems += found
    print("Upgrade, expected differences:\n" + "\n".join(f"  {line}" for line in expected or ["none"]))
    must(run(NEW, upgraded, "-c", CHILD, "start"), "the new release's second start")
    if snapshot(upgraded) != after:
        problems.append("a second start changed the database again")
    else:
        print("A second start changed nothing.")

    def render(code: Path, db_file: Path, label: str) -> None:
        result = run(code, db_file, "-c", CHILD, "render")
        print(f"{label}:\n{result.stdout.rstrip()}")
        if result.returncode:
            problems.append(f"{label}: pages failed\n{result.stderr[-1500:]}")

    new_pages, restored, same = tmp / "new.db", tmp / "restored.db", tmp / "same.db"
    shutil.copyfile(upgraded, new_pages)
    shutil.copyfile(before_db, restored)
    if restored.read_bytes() != before_db.read_bytes():
        problems.append("the restored copy differs from the original")
    copy_db(upgraded, same)
    render(NEW, new_pages, "New release on the upgraded file")
    render(old, restored, "Rollback A, old release on the copy made before the upgrade")
    render(old, same, "Rollback B, old release on the upgraded file")

    for label, source in (("after the upgrade", upgraded), ("made before the upgrade", before_db)):
        backup, empty = tmp / f"backup-{source.stem}.db", tmp / f"empty-{source.stem}" / "finance.db"
        if source == upgraded:
            must(run(NEW, upgraded, "-m", "app.cli", "backup", str(backup)), "the new release's backup")
        else:
            shutil.copyfile(source, backup)
        result = run(NEW, empty, "-m", "app.cli", "restore", str(backup))
        if result.returncode:
            problems.append(f"restore of a backup {label}: {result.stderr[-500:]}")
            continue
        wanted, got = snapshot(source), snapshot(empty)
        lost = [t for t, v in wanted["tables"].items() if t not in ("login_sessions", "auth_challenges", "invites")
                and len(got["tables"][t]["rows"]) < len(v["rows"])]
        if lost or got["totals"] != wanted["totals"]:
            problems.append(f"restore of a backup {label} lost data: {', '.join(lost) or 'totals differ'}")
        else:
            print(f"A backup {label} restores into an empty app with the same rows and totals.")
    return problems


def main() -> None:
    p = argparse.ArgumentParser(description="Rehearse the upgrade and the rollback on copies.")
    p.add_argument("--old-app", required=True, type=Path, help="folder holding the previous release's app/")
    p.add_argument("--db", type=Path, help="database to rehearse on (only read); default: demo data")
    args = p.parse_args()
    old = args.old_app.resolve()
    if not (old / "app" / "db.py").is_file() or old == NEW:
        sys.exit(f"{old} is not a previous release: it needs its own app/ folder.")
    if args.db and not args.db.is_file():
        sys.exit(f"No database at {args.db}")
    with tempfile.TemporaryDirectory() as tmp:
        problems = rehearse(old, args.db, Path(tmp))
    if problems:
        sys.exit("PROBLEMS:\n" + "\n".join(f"  {line}" for line in problems))
    print("All checks passed.")


if __name__ == "__main__":
    main()
