"""Snowflake access for the console — read paths only, by construction.

The agent's central invariant is that every side effect sits behind the
deterministic checks in `runner.py`. The console is a *viewer*: it renders what
already happened. It has no business writing anything, so this wrapper exposes
`query` and nothing else — there is deliberately no `execute` here for a future
"just one small UPDATE" to reach for. If the console ever needs to write, that
should be an argued change to this file, not an accident in a route handler.

Connections are held rather than opened per request (a dashboard polls every few
seconds and a fresh Snowflake session per poll is pure latency), but any failure
drops the handle so the next call reconnects. That covers the two things that
actually happen in practice: an idle session timing out, and a rotated SPCS
OAuth token.
"""

from __future__ import annotations

import logging
import threading
from typing import Any

from snow_gent.config import Config
from snow_gent.db import connect

log = logging.getLogger(__name__)

# A dashboard query that has not answered in a minute is not going to. Bound it
# server-side so a stalled statement cannot pin the connection indefinitely.
STATEMENT_TIMEOUT_SECONDS = 60

# How long a request will wait for the connection to come free before giving up.
# Every query serialises on one lock, so without this a single wedged statement
# blocks each subsequent request forever: uvicorn's sync threadpool fills with
# blocked threads and the whole app stops answering — including /healthz. Failing
# one request loudly is strictly better than taking the process down quietly.
LOCK_WAIT_SECONDS = 75


class QueryBusyError(RuntimeError):
    """Raised when the connection did not come free in time."""


class ReadOnlyDb:
    """A lazily-connected, lock-guarded, read-only Snowflake handle."""

    def __init__(self, cfg: Config) -> None:
        self._cfg = cfg
        self._conn: Any | None = None
        self._lock = threading.Lock()

    def query(self, sql: str, params: dict[str, Any] | None = None) -> list[dict]:
        """Run one statement and return dict rows.

        The lock serialises access to a single shared connection. Dashboard
        traffic is a handful of queries every few seconds, so contention is not
        a concern and one connection is simpler to reason about than a pool.
        """
        import snowflake.connector

        if not self._lock.acquire(timeout=LOCK_WAIT_SECONDS):
            raise QueryBusyError(
                "the Snowflake connection is busy; a previous query has not returned"
            )
        try:
            for attempt in (1, 2):
                conn = self._ensure_connection()
                try:
                    with conn.cursor(snowflake.connector.DictCursor) as cur:
                        cur.execute(sql, params)
                        return cur.fetchall()
                except Exception:
                    # First failure is usually a dead session; drop it and retry
                    # once on a fresh connection. A second failure is real.
                    self._discard()
                    if attempt == 2:
                        raise
                    log.warning("query failed, reconnecting and retrying once", exc_info=True)
            return []  # unreachable; keeps the type checker honest
        finally:
            self._lock.release()

    def _ensure_connection(self) -> Any:
        if self._conn is None:
            log.info("opening Snowflake connection for the console")
            conn = connect(self._cfg)
            try:
                with conn.cursor() as cur:
                    # Session-level only: this bounds how long a statement may
                    # run, and is the one thing set here that is not a read.
                    cur.execute(
                        "ALTER SESSION SET STATEMENT_TIMEOUT_IN_SECONDS = "
                        f"{STATEMENT_TIMEOUT_SECONDS}"
                    )
            except Exception:  # noqa: BLE001 - a missing timeout is not fatal
                log.warning("could not set statement timeout", exc_info=True)
            self._conn = conn
        return self._conn

    def _discard(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:  # noqa: BLE001 - closing must never mask the real error
                log.debug("error closing connection", exc_info=True)
            self._conn = None

    def close(self) -> None:
        with self._lock:
            self._discard()
