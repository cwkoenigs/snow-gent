"""Health endpoint and the long-running service loop.

SPCS needs a readiness probe to consider the container healthy, so there is a
minimal stdlib HTTP server on a background thread — no web framework, because
this serves exactly two endpoints and adding aiohttp to the image for that would
be silly.

The loop itself is deliberately simple: sleep, run a cycle, repeat. A cycle that
raises is logged and the loop continues; an agent that dies on the first
malformed log line is worse than no agent.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

from .config import Config
from .db import Db, connect
from .reflect import Reflector
from .runner import Runner

log = logging.getLogger(__name__)


class _State:
    """Shared, lock-free-by-convention status snapshot for the probe."""

    def __init__(self) -> None:
        self.started_at = datetime.now(UTC)
        self.last_run_at: datetime | None = None
        self.last_run_status: str = "pending"
        self.last_run_summary: dict[str, Any] = {}
        self.consecutive_failures = 0
        self.total_runs = 0

    def snapshot(self) -> dict[str, Any]:
        return {
            "status": "ok" if self.consecutive_failures < 3 else "degraded",
            "started_at": self.started_at.isoformat(),
            "last_run_at": self.last_run_at.isoformat() if self.last_run_at else None,
            "last_run_status": self.last_run_status,
            "consecutive_failures": self.consecutive_failures,
            "total_runs": self.total_runs,
            "last_run": self.last_run_summary,
        }


def _make_handler(state: _State) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - required by BaseHTTPRequestHandler
            if self.path in ("/healthz", "/"):
                self._json(200, {"status": "ok"})
            elif self.path == "/status":
                self._json(200, state.snapshot())
            else:
                self._json(404, {"error": "not found"})

        def _json(self, code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, default=str).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt: str, *args: Any) -> None:
            # Probe traffic every few seconds would otherwise drown the real logs.
            log.debug("http: " + fmt, *args)

    return Handler


def start_health_server(cfg: Config, state: _State) -> HTTPServer:
    server = HTTPServer(("0.0.0.0", cfg.health_port), _make_handler(state))
    thread = threading.Thread(target=server.serve_forever, daemon=True, name="health")
    thread.start()
    log.info("health endpoint listening on :%d", cfg.health_port)
    return server


def serve(cfg: Config, *, reflect_every_runs: int = 0) -> None:
    """Run cycles forever.

    The connection is re-established per cycle rather than held open. In SPCS
    the OAuth token is short-lived and rotated on disk, so a long-held
    connection eventually fails in a way that is tedious to recover from;
    reconnecting each cycle picks up the fresh token for free.
    """
    state = _State()
    start_health_server(cfg, state)

    log.info(
        "snow-gent starting: interval=%ds lookback=%dm sources=%s dry_run=%s",
        cfg.poll_interval_seconds, cfg.lookback_minutes, ",".join(cfg.sources), cfg.dry_run,
    )
    if cfg.dry_run:
        log.warning("DRY RUN — decisions will be recorded but no email will be sent")

    while True:
        cycle_started = time.monotonic()
        db: Db | None = None
        try:
            db = Db(connect(cfg))
            summary = Runner(db, cfg).run_once()

            state.last_run_at = datetime.now(UTC)
            state.total_runs += 1
            state.last_run_summary = {
                k: v for k, v in summary.items() if k != "episodes"
            }
            if summary.get("error"):
                state.last_run_status = "failed"
                state.consecutive_failures += 1
            else:
                state.last_run_status = "ok"
                state.consecutive_failures = 0

            if reflect_every_runs and state.total_runs % reflect_every_runs == 0:
                log.info("running scheduled reflection pass")
                Reflector(db, cfg).run()

        except Exception:  # noqa: BLE001 - the loop must outlive any single cycle
            log.exception("cycle failed")
            state.last_run_status = "failed"
            state.consecutive_failures += 1
        finally:
            if db is not None:
                db.close()

        elapsed = time.monotonic() - cycle_started
        sleep_for = max(cfg.poll_interval_seconds - elapsed, 5)
        if elapsed > cfg.poll_interval_seconds:
            log.warning(
                "cycle took %.0fs, longer than the %ds interval; consider a longer "
                "interval or a lower group cap",
                elapsed, cfg.poll_interval_seconds,
            )
        log.debug("sleeping %.0fs", sleep_for)
        time.sleep(sleep_for)
