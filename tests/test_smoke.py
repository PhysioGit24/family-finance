"""scripts/smoke_test.py against a real server."""
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
import uvicorn

SCRIPT = Path(__file__).parent.parent / "scripts" / "smoke_test.py"


@pytest.fixture()
def server(tmp_path, monkeypatch):
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    address = f"http://localhost:{sock.getsockname()[1]}"
    monkeypatch.setenv("FD_DB_PATH", str(tmp_path / "f.db"))
    monkeypatch.setenv("FD_ORIGIN", address)
    monkeypatch.setenv("FD_RP_ID", "localhost")
    from app.main import create_app
    running = uvicorn.Server(uvicorn.Config(create_app(), log_level="critical"))
    thread = threading.Thread(target=running.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    while not running.started:
        assert thread.is_alive()
        time.sleep(0.01)
    yield address
    running.should_exit = True
    thread.join(5)
    sock.close()


def smoke(*args):
    return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, timeout=60)


def test_passes_on_a_healthy_server_without_counting_a_failed_sign_in(server, tmp_path):
    done = smoke(server, "--allow-write")
    assert done.returncode == 0, done.stdout + done.stderr
    from app import db
    conn = db.connect()
    assert not conn.execute("SELECT 1 FROM audit_log WHERE action = 'login_failed'").fetchone()
    conn.close()


def test_fails_when_the_server_expects_another_origin(server, monkeypatch):
    monkeypatch.setenv("FD_ORIGIN", "http://localhost:1")  # set for another port
    done = smoke(server)
    assert done.returncode == 1
    assert "FAIL  request from this address is let through" in done.stdout
