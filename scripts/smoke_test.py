"""Quick checks that a deployed Alloc answers as it should. Standard library only; exits 1 on any failure.

    python scripts/smoke_test.py https://address [--allow-write]            the server
    python scripts/smoke_test.py https://address --phone [--relay wss://r]  the phone version and its price relay

The address is the one typed in the browser: it is sent as the Origin, so it must be FD_ORIGIN on a
server, and one of RELAY_ORIGINS for a relay. Nothing is printed from pages, cookies or tokens.
--allow-write asks for one sign-in challenge (a short-lived row; not counted as a failed sign-in).
"""
import argparse
import base64
import http.client
import json
import os
import re
import ssl
import sys
import time
from urllib.parse import quote, urljoin, urlsplit

TIMEOUT, TOTAL = 10, 55  # seconds: one network wait, and the whole run
FOREIGN = "https://smoke-test.invalid"


class Failed(Exception):
    pass


def expect(condition, reason):
    if not condition:
        raise Failed(reason)


class Smoke:
    def __init__(self, address, insecure=False):
        parts = urlsplit(address)
        expect(parts.scheme in ("http", "https") and parts.hostname, "the address must start with http:// or https://")
        default = {"http": 80, "https": 443}[parts.scheme]
        host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
        # As a browser writes it: lower case, no default port, no path.
        self.origin = f"{parts.scheme}://{host}" + (f":{parts.port}" if parts.port not in (None, default) else "")
        self.base = address.rstrip("/") + "/"
        self.https = parts.scheme == "https"
        self.tls = ssl._create_unverified_context() if insecure else ssl.create_default_context()
        self.deadline = time.monotonic() + TOTAL
        self.failures = 0

    def left(self):
        left = self.deadline - time.monotonic()
        expect(left > 0, "out of time")
        return min(TIMEOUT, left)

    def request(self, url, method="GET", headers=None, read=True):
        """(status, headers, body). Redirects are not followed."""
        parts = urlsplit(url)
        if parts.scheme in ("https", "wss"):
            conn = http.client.HTTPSConnection(parts.hostname, parts.port, timeout=self.left(), context=self.tls)
        else:
            conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=self.left())
        try:
            target = quote(parts.path or "/", safe="/%") + (f"?{parts.query}" if parts.query else "")
            conn.request(method, target, body=b"" if method == "POST" else None, headers=headers or {})
            response = conn.getresponse()
            body = bytearray()
            while read and response.status != 101 and (chunk := response.read1(65536)):
                body += chunk
                self.left()
            return response.status, response.headers, bytes(body)
        finally:
            conn.close()

    def check(self, name, run):
        try:
            run()
            print(f"ok    {name}")
        except Exception as exc:  # any failure is a failed check, and the rest still run
            self.failures += 1
            reason = str(exc) if isinstance(exc, Failed) else f"{type(exc).__name__}: {exc}"
            print(f"FAIL  {name}: {reason[:160]}")

    def get(self, path, kind=None, method="GET", headers=None, status=200, read=True):
        got, head, body = self.request(urljoin(self.base, path), method, headers, read)
        expect(got == status, f"status {got}, expected {status}")
        if kind:
            expect(kind in head.get("content-type", ""), f"content type {head.get('content-type')!r}, expected {kind}")
        return head, body

    def server(self, allow_write):
        def healthz():
            expect(self.get("healthz")[1] == b"ok", "did not answer ok")

        def login():
            head, _ = self.get("login", "text/html")
            wanted = {"content-security-policy": "default-src 'self'", "x-content-type-options": "nosniff",
                      "x-frame-options": "DENY", "referrer-policy": "same-origin", "cache-control": "no-store"}
            if self.https:
                wanted["strict-transport-security"] = "max-age="
            wrong = [name for name, value in wanted.items() if value not in head.get(name, "")]
            expect(not wrong, "missing or wrong headers: " + ", ".join(wrong))

        def signed_out():
            got, head, _ = self.request(self.base)
            where = urlsplit(head.get("location", "")).path
            expect(300 <= got < 400 and where.endswith("/login"), f"status {got}, not sent to /login")

        def font():
            expect(self.get("static/fonts/rubik-latin.woff2")[1][:4] == b"wOF2", "not a font file")

        def foreign():
            self.get("auth/login/options", method="POST", headers={"Origin": FOREIGN}, status=403)

        def own_origin():
            # /healthz takes no POST, so 405 means the request got past the origin check without changing anything.
            got = self.request(self.base + "healthz", "POST", {"Origin": self.origin})[0]
            expect(got == 405, f"status {got}" + (f": FD_ORIGIN is not {self.origin}" if got == 403 else ""))

        def manifest():
            expect(json.loads(self.get("manifest.json", "json")[1]).get("name"), "no app name")

        def challenge():
            got, _, body = self.request(self.base + "auth/login/options", "POST", {"Origin": self.origin})
            expect(got != 429, "status 429: too many failed sign-ins lately, try again in 15 minutes")
            expect(got == 200, f"status {got}")
            expect(json.loads(body).get("challenge"), "no challenge in the answer")

        self.check("health check answers", healthz)
        self.check("sign-in page and security headers", login)
        self.check("signed out goes to sign-in", signed_out)
        self.check("style sheet loads", lambda: self.get("static/style.css", "text/css"))
        self.check("font loads", font)
        self.check("request from another site is refused", foreign)
        self.check("request from this address is let through", own_origin)
        self.check("home screen manifest", manifest)
        if allow_write:
            self.check("sign-in can start (writes one challenge)", challenge)

    def phone(self):
        kinds = {".js": "javascript", ".mjs": "javascript", ".wasm": "application/wasm", ".html": "text/html",
                 ".css": "text/css", ".json": "json", ".png": "image/png", ".svg": "image/svg"}
        files = []

        def index():
            head, body = self.get("", "text/html")
            policy = head.get("content-security-policy", "") or body.decode("utf-8", "replace")
            expect("default-src 'self'" in policy, "no content security policy")

        def worker():
            found = re.search(rb"const FILES = (\[.*?\]);", self.get("sw.js", "javascript")[1])
            expect(found, "sw.js has no list of files")
            files.extend(json.loads(found[1]))
            expect(files, "the list of files is empty")

        def every_file():
            expect(files, "no list of files to check")
            bad = []
            for name in files:
                try:
                    head, _ = self.get(name, read=False)
                    kind = head.get("content-type", "").lower()
                    suffix = os.path.splitext(name)[1]
                    expect(kinds[suffix] in kind if suffix in kinds else kind and "text/html" not in kind,
                           f"content type {kind!r}")
                except Exception as exc:
                    bad.append(f"{name} ({exc})")
            expect(not bad, f"{len(bad)} of {len(files)}: " + "; ".join(bad[:2]))

        self.check("start page and its security policy", index)
        self.check("offline worker lists its files", worker)
        self.check("every listed file loads, no redirect, right type", every_file)

    def relay(self, url):
        def upgrade(origin, status):
            def run():
                expect(urlsplit(url).scheme in ("ws", "wss"), "the relay address must start with ws:// or wss://")
                got = self.request(url.rstrip("/") + "/", headers={
                    "Upgrade": "websocket", "Connection": "Upgrade", "Sec-WebSocket-Version": "13",
                    "Sec-WebSocket-Key": base64.b64encode(os.urandom(16)).decode(), "Origin": origin})[0]
                expect(got == status, f"status {got}, expected {status}")
            return run

        def plain():
            got = self.request(re.sub("^ws", "http", url.rstrip("/") + "/"))[0]
            expect(got == 404, f"status {got}, expected 404")

        self.check("relay accepts this address", upgrade(self.origin, 101))
        self.check("relay refuses another site", upgrade(FOREIGN, 403))
        self.check("relay answers nothing over plain HTTP", plain)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("address", help="the address the app is opened at")
    parser.add_argument("--phone", action="store_true", help="check the phone version's files instead of a server")
    parser.add_argument("--relay", metavar="wss://...", help="also check the price relay")
    parser.add_argument("--allow-write", action="store_true", help="server only: also start a sign-in")
    parser.add_argument("--insecure", action="store_true", help="accept any certificate")
    args = parser.parse_args(argv)
    try:
        smoke = Smoke(args.address, args.insecure)
    except (Failed, ValueError) as exc:
        parser.error(str(exc))
    if args.phone:
        smoke.phone()
    else:
        smoke.server(args.allow_write)
    if args.relay:
        smoke.relay(args.relay)
    print(f"{smoke.failures} failed" if smoke.failures else "all passed")
    return 1 if smoke.failures else 0


if __name__ == "__main__":
    sys.exit(main())
