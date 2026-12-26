"""How fast Alloc's pages answer for one household, and under three times that. Standard library only here; exits 1 on a missed limit.

    python scripts/load_test.py                                        a throwaway server with years of made-up data
    python scripts/load_test.py --url http://localhost:8080 --cookie-file f   a running server, reading pages only

The cookie file holds the signed-in session cookie ("name=value", or just the value). It is never printed.
"""
import argparse
import http.client
import json
import math
import os
import random
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from base64 import b64encode
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
LOCAL_HOSTS = ("localhost", "127.0.0.1")
TIMEOUT = 30
# name, people, seconds, pause between clicks
STAGES = [("baseline", 2, 24, 0.3), ("spike", 6, 15, 0.3), ("recovery", 2, 15, 0.3)]


def percentile(values, p):
    """Nearest rank: the smallest value that at least p% of the values do not exceed."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(p * len(ordered) / 100) - 1)]


def missed(results, p95, p99, spike_p95, errors):
    """results: {stage: [(page, ms, ok), ...]}. The limits that were not met, in words."""
    out, bad = [], sum(not ok for rows in results.values() for *_, ok in rows)
    if bad > errors:
        out.append(f"{bad} errors (limit {errors})")
    for stage, rows in results.items():
        if not rows:
            out.append(f"{stage}: no requests")
            continue
        limits = [(95, spike_p95)] if stage == "spike" else [(95, p95), (99, p99)]
        for p, limit in limits:
            got = percentile([ms for _, ms, _ in rows], p)
            if not got < limit:
                out.append(f"{stage}: p{p} {got:.0f} ms (limit under {limit:g} ms)")
    return out


def pages_for(account):
    today = date.today()
    return ["/", "/?range=all", "/accounts", "/accounts/goal/long_term", f"/accounts/{account}/edit", "/funds",
            "/goals", f"/session/{today:%Y-%m}", "/returns", "/networth", "/retirement", "/exposure",
            "/calculator?amount=5000", f"/year/{today.year - 1}", "/log", "/audit", "/tracks", "/more", "/settings"]


# ---- the throwaway server -----------------------------------------------------

def add_history(conn, years):
    """On top of seed_demo's year: 12 funds, a price and an estimated balance every day for `years` years."""
    rng, today = random.Random(2), date.today()
    days = [(today - timedelta(days=k)).isoformat() for k in range(365 * years, 0, -1)]
    for n in range(4):
        conn.execute("INSERT INTO accounts (id, name, symbol, bucket, institution, price_source, shares, invested, "
                     "exposure_market, exposure_currency) VALUES (new_id(), ?, ?, 'long_term', 'Example Broker', 'yahoo', "
                     "100, 900000, 'global', 'ILS')", (f"Demo Extra {n}", f"DEMO-X{n}"))
    funds = conn.execute("SELECT a.id, a.symbol, a.price_source, (SELECT balance FROM snapshots s WHERE s.account_id = a.id "
                         "ORDER BY date DESC, id DESC LIMIT 1) AS balance FROM accounts a").fetchall()
    for fund in funds:
        balance = fund["balance"] or 1_000_000
        conn.executemany("INSERT INTO snapshots (id, account_id, date, balance, kind, created_at) "
                         "VALUES (new_id(), ?, ?, ?, 'estimated', ?)",
                         [(fund["id"], d, round(balance * rng.uniform(0.95, 1.05)), d + "T06:00:00+00:00") for d in days])
        if fund["price_source"]:
            conn.executemany("INSERT OR IGNORE INTO market_data (source, symbol, date, kind, value, currency, fetched_at) "
                             "VALUES ('yahoo', ?, ?, 'price', ?, 'ILS', ?)",
                             [(fund["symbol"], d, rng.uniform(90, 110), d) for d in days + [today.isoformat()]])
    conn.executemany("INSERT OR IGNORE INTO market_data (source, symbol, date, kind, value, currency, fetched_at) "
                     "VALUES ('yahoo', 'SPY', ?, 'price', ?, 'USD', ?)",
                     [((today - timedelta(weeks=k)).isoformat(), rng.uniform(100, 150), "x") for k in range(52 * 30)])
    conn.executemany("INSERT OR IGNORE INTO fx (date, currency, rate) VALUES (?, 'USD', 3.5)", [(d,) for d in days])
    conn.executemany("INSERT INTO audit_log (id, ts, user, action) VALUES (new_id(), ?, 'Demo One', 'login')",
                     [(d + "T06:00:00+00:00",) for d in days for _ in range(3)])
    # Approved months older than the ones seed_demo made.
    month = date.fromisoformat(days[0]).replace(day=1)
    oldest = conn.execute("SELECT MIN(month) FROM sessions").fetchone()[0]
    while f"{month:%Y-%m}" < oldest:
        sid = conn.execute("INSERT INTO sessions (id, month, savings_amount, created_at) VALUES (new_id(), ?, 600000, ?)",
                           (f"{month:%Y-%m}", month.isoformat())).lastrowid
        conn.execute("INSERT INTO allocations VALUES (?, 'long_term', 600000)", (sid,))
        conn.execute("UPDATE sessions SET status = 'approved', approved_at = ? WHERE id = ?",
                     (month.isoformat() + "T10:00:00+00:00", sid))
        month = (month + timedelta(days=32)).replace(day=1)
    conn.commit()


def server_env(path, port):
    """Nothing from the caller's FD_ settings, and no way out to real price sites."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("FD_")}
    dead = "http://127.0.0.1:9"
    env.update(FD_DB_PATH=str(path), FD_ORIGIN=f"http://localhost:{port}", FD_RP_ID="localhost", FD_NO_AUTOAPP="1",
               FD_SECRET_KEY=secrets.token_hex(32), HTTP_PROXY=dead, HTTPS_PROXY=dead, http_proxy=dead,
               https_proxy=dead, NO_PROXY="localhost,127.0.0.1", no_proxy="localhost,127.0.0.1")
    return env


def make_database(env, years):
    """Returns the signed cookie. Run with `env` in os.environ."""
    sys.path.insert(0, str(ROOT))
    from itsdangerous import TimestampSigner  # what the server's cookie middleware signs with

    from app import auth, db, gains
    from scripts import seed_demo

    conn = db.connect()
    db.init(conn)
    seed_demo.seed(conn)
    add_history(conn, years)
    gains.set_up(conn)
    user = conn.execute("SELECT id, name FROM users ORDER BY id").fetchone()
    request = SimpleNamespace(state=SimpleNamespace(db=conn), session={})
    auth._start_session(request, user)
    conn.close()
    signed = TimestampSigner(env["FD_SECRET_KEY"]).sign(b64encode(json.dumps(request.session).encode()))
    return "fd_session=" + signed.decode()


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


SERVE = ("import uvicorn; from app import main; uvicorn.run(main.create_app(), host='127.0.0.1', port={}, "
         "access_log=False, log_level='warning')")


def start_server(env, port, log):
    proc = subprocess.Popen([sys.executable, "-c", SERVE.format(port)], cwd=ROOT, env=env, stdout=log, stderr=log)
    for _ in range(200):
        if proc.poll() is not None:
            break
        try:
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
            return proc
        except OSError:
            time.sleep(0.05)
    proc.kill()
    log.seek(0)
    sys.exit("the server did not start:\n" + log.read()[-2000:])


def memory_mb(pid):
    try:
        status = Path(f"/proc/{pid}/status").read_text()
    except OSError:
        return None
    return int(re.search(r"VmRSS:\s+(\d+)", status)[1]) / 1024


# ---- the load -----------------------------------------------------------------

class Client:
    def __init__(self, url, cookie):
        parts = urlsplit(url)
        self.https, self.host, self.port = parts.scheme == "https", parts.hostname, parts.port
        self.origin = f"{parts.scheme}://{parts.netloc}"
        self.cookie = cookie

    def fetch(self, path, form=None):
        """(status, body, milliseconds). Redirects are not followed."""
        kind = http.client.HTTPSConnection if self.https else http.client.HTTPConnection
        conn = kind(self.host, self.port, timeout=TIMEOUT)
        headers = {"Cookie": self.cookie}
        if form:
            headers.update({"Origin": self.origin, "Content-Type": "application/x-www-form-urlencoded"})
        start = time.perf_counter()
        try:
            conn.request("POST" if form else "GET", path, body=form, headers=headers)
            response = conn.getresponse()
            body = response.read()
            return response.status, body, (time.perf_counter() - start) * 1000
        finally:
            conn.close()


def run_stage(client, pages, people, seconds, pause, write):
    rows, until = [], time.monotonic() + seconds

    def person(n):
        rng = random.Random(n)
        while time.monotonic() < until:
            order = rng.sample(pages, len(pages))
            if write and n == 0:  # one safe write each time round: the same language again
                order.insert(len(order) // 2, "POST /settings/language")
            for page in order:
                if time.monotonic() >= until:
                    return
                post = page.startswith("POST ")
                start = time.perf_counter()
                try:
                    status, _, ms = client.fetch(page.removeprefix("POST "), "language=en" if post else None)
                    ok = status == (303 if post else 200)
                except (OSError, http.client.HTTPException):
                    ms, ok = (time.perf_counter() - start) * 1000, False
                rows.append((page, ms, ok))
                time.sleep(pause * rng.uniform(0.5, 1.5))

    threads = [threading.Thread(target=person, args=(n,)) for n in range(people)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return rows


def table(title, groups, seconds=None):
    print(f"\n{title:<28}{'count':>6}{'p50':>7}{'p95':>7}{'p99':>7}{'max':>7}{'errors':>8}" + ("  req/s" if seconds else ""))
    for name, rows in groups:
        if not rows:
            continue
        ms = [m for _, m, _ in rows]
        line = f"{name:<28}{len(ms):>6}" + "".join(f"{percentile(ms, p):>7.0f}" for p in (50, 95, 99, 100))
        line += f"{sum(not ok for *_, ok in rows):>8}"
        print(line + (f"{len(rows) / seconds[name]:>7.1f}" if seconds else ""))


def run(client, args, pid=None, write=False):
    status, body, _ = client.fetch("/accounts")
    if status != 200:
        print(f"FAIL  /accounts answered {status}: is the cookie a signed-in one?")
        return 1
    found = re.search(rb"/accounts/(\d+)/edit", body)
    pages = pages_for(found[1].decode() if found else 1)
    for page in pages:  # warm up, so templates and caches are not counted
        client.fetch(page)
    before = memory_mb(pid) if pid else None
    results, seconds = {}, {}
    for name, people, length, pause in STAGES:
        start = time.monotonic()
        results[name] = run_stage(client, pages, people, length * args.seconds_scale, pause, write)
        seconds[name] = time.monotonic() - start
    table("page (ms, all stages)", [(p, [r for rows in results.values() for r in rows if r[0] == p])
                                    for p in pages + ["POST /settings/language"]])
    table("stage (ms)", results.items(), seconds)
    if before:
        after = memory_mb(pid)
        if after is None:
            print("\nserver memory: the server is gone")
        else:
            grew = after - before > max(10, before * 0.1)
            print(f"\nserver memory: {before:.0f} MB before, {after:.0f} MB after: "
                  + ("it GROWS during the run" if grew else "no real growth"))
    failures = missed(results, args.p95, args.p99, args.spike_p95, args.errors)
    for reason in failures:
        print("FAIL  " + reason)
    if not failures:
        print("all limits met")
    return 1 if failures else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--url", help="test a server that is already running (reads pages only)")
    parser.add_argument("--cookie-file", help="file with its signed-in session cookie")
    parser.add_argument("--i-know-this-is-not-production", action="store_true", help="allow an address other than this computer")
    parser.add_argument("--years", type=int, default=3, help="years of made-up data (default 3)")
    parser.add_argument("--port", type=int, help="port for the throwaway server (default: a free one)")
    parser.add_argument("--p95", type=float, default=500, help="ms, baseline and recovery (default 500)")
    parser.add_argument("--p99", type=float, default=1000, help="ms, baseline and recovery (default 1000)")
    parser.add_argument("--spike-p95", type=float, default=1500, help="ms, in the spike (default 1500)")
    parser.add_argument("--errors", type=int, default=0, help="errors allowed (default 0)")
    parser.add_argument("--seconds-scale", type=float, default=1, help="make every stage longer or shorter")
    args = parser.parse_args(argv)
    print(f"load average: {os.getloadavg()[0]:.1f}" if hasattr(os, "getloadavg") else "load average: unknown")

    if args.url or args.cookie_file:
        if not (args.url and args.cookie_file):
            parser.error("--url and --cookie-file go together")
        parts = urlsplit(args.url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            parser.error("the address must start with http:// or https://")
        if parts.hostname not in LOCAL_HOSTS and not args.i_know_this_is_not_production:
            parser.error("that address is not this computer; add --i-know-this-is-not-production if it is safe to load")
        cookie = Path(args.cookie_file).read_text().strip()
        if not cookie.startswith(("fd_session=", "__Host-fd_session=")):
            cookie = ("__Host-fd_session=" if parts.scheme == "https" else "fd_session=") + cookie
        return run(Client(args.url, cookie), args)

    folder = tempfile.mkdtemp(prefix="alloc-load-")
    saved, proc = dict(os.environ), None
    try:
        port = args.port or free_port()
        env = server_env(Path(folder) / "load.db", port)
        os.environ.clear()
        os.environ.update(env)
        cookie = make_database(env, args.years)
        with open(Path(folder) / "server.log", "w+") as log:
            proc = start_server(env, port, log)
            code = run(Client(f"http://localhost:{port}", cookie), args, proc.pid, write=True)
            if code:
                log.seek(0)
                print(log.read()[-1500:])
        return code
    finally:
        if proc:
            proc.terminate()
            proc.wait(timeout=10)
        os.environ.clear()
        os.environ.update(saved)
        shutil.rmtree(folder, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
