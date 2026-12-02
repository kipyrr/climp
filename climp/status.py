"""Report Climp's health to the K.I.P.S. status board (kipyre).

Off until a token exists: put the STATUS_TOKEN value in
%LOCALAPPDATA%\\climp\\status_token.txt (one line, nothing else). Without that
file every call here does nothing.

Reports never block or break uploading: each one is sent on its own daemon
thread with a short timeout, and every error is swallowed and logged at
debug level. Every report carries next_run (now + HEARTBEAT_EVERY + slack),
so when the PC is off the board shows Climp as "offline" rather than failed.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

log = logging.getLogger(__name__)

STATUS_URL = os.environ.get("CLIMP_STATUS_URL", "https://kipyre.kip-is-so-cool.workers.dev/status")
HEARTBEAT_EVERY = 30 * 60  # seconds
SLACK = 5 * 60


def _token_path() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "climp" / "status_token.txt"


def _token() -> str | None:
    try:
        token = _token_path().read_text(encoding="utf-8-sig").strip()
        return token or None
    except OSError:
        return None


def _send(payload: dict, token: str, timeout: float) -> None:
    try:
        req = urllib.request.Request(
            STATUS_URL,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp.read()
    except Exception:
        log.debug("status report failed", exc_info=True)


def report(result: str, note: str, expect_next: bool = True, wait: bool = False) -> None:
    """result: ok | failed | offline. wait=True only at shutdown."""
    token = _token()
    if not token:
        return
    payload = {"agent": "climp", "result": result, "note": note[:160]}
    if expect_next:
        nxt = datetime.now(timezone.utc) + timedelta(seconds=HEARTBEAT_EVERY + SLACK)
        payload["next_run"] = nxt.isoformat()
    if wait:
        _send(payload, token, timeout=4)
    else:
        threading.Thread(target=_send, args=(payload, token, 10), name="status-report", daemon=True).start()


def start_heartbeat(stop_event: threading.Event, summary) -> threading.Thread:
    """Check in every HEARTBEAT_EVERY seconds with summary(), e.g. "Running, 2 waiting"."""

    def loop() -> None:
        while not stop_event.is_set():
            try:
                report("ok", summary())
            except Exception:
                log.debug("heartbeat failed", exc_info=True)
            stop_event.wait(HEARTBEAT_EVERY)

    t = threading.Thread(target=loop, name="status-heartbeat", daemon=True)
    t.start()
    return t
