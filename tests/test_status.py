"""The status reporter: silent without a token, correct with one, harmless when the board is down."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from climp import status


@pytest.fixture
def appdata(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    (tmp_path / "climp").mkdir()
    return tmp_path / "climp"


@pytest.fixture
def board(monkeypatch):
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            received.append((self.headers["Authorization"], json.loads(body)))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"recorded")

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(status, "STATUS_URL", f"http://127.0.0.1:{server.server_port}/status")
    yield received
    server.shutdown()


def test_no_token_means_no_report(appdata, board):
    status.report("ok", "Uploaded a clip", wait=True)
    assert board == []


def test_report_carries_token_result_and_next_run(appdata, board):
    (appdata / "status_token.txt").write_text("tok123\n")
    status.report("ok", "Uploaded a clip", wait=True)
    auth, body = board[0]
    assert auth == "Bearer tok123"
    assert body["agent"] == "climp" and body["result"] == "ok" and body["note"] == "Uploaded a clip"
    assert "next_run" in body


def test_shutdown_report_has_no_next_run(appdata, board):
    (appdata / "status_token.txt").write_text("tok123")
    status.report("offline", "Climp was closed", expect_next=False, wait=True)
    assert "next_run" not in board[0][1]


def test_board_down_does_not_raise(appdata, monkeypatch):
    (appdata / "status_token.txt").write_text("tok123")
    monkeypatch.setattr(status, "STATUS_URL", "http://127.0.0.1:9/status")
    status.report("failed", "x", wait=True)  # nothing listening: must not raise
