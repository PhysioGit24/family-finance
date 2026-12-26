import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from scripts import load_test


def test_percentile_is_the_nearest_rank():
    values = list(range(100, 0, -1))
    assert [load_test.percentile(values, p) for p in (50, 95, 99, 100)] == [50, 95, 99, 100]
    assert load_test.percentile([7], 99) == 7
    assert load_test.percentile([1, 2, 3], 50) == 2


@pytest.mark.parametrize("url", ["http://example.com", "http://127.0.0.1.example.com:8080"])
def test_another_address_is_refused(url, tmp_path, capsys):
    cookie = tmp_path / "cookie"
    cookie.write_text("secret-value")
    with pytest.raises(SystemExit) as stop:
        load_test.main(["--url", url, "--cookie-file", str(cookie)])
    assert stop.value.code == 2
    shown = capsys.readouterr()
    assert "not this computer" in shown.err and "secret-value" not in shown.out + shown.err


class Page(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'<a href="/accounts/1/edit">')

    def log_message(self, *args):
        pass


def test_a_missed_limit_exits_1(tmp_path, capsys):
    server = ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    cookie = tmp_path / "cookie"
    cookie.write_text("secret-value")
    args = ["--url", f"http://127.0.0.1:{server.server_port}", "--cookie-file", str(cookie), "--seconds-scale", "0.02"]
    try:
        assert load_test.main(args) == 0
        assert load_test.main(args + ["--p95", "0"]) == 1
    finally:
        server.shutdown()
        server.server_close()
    shown = capsys.readouterr().out
    assert "FAIL  baseline: p95" in shown and "secret-value" not in shown
