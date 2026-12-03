"""Snowflake access for the console — reads, plus exactly one fixed write.

The agent's central invariant is that every side effect sits behind the
deterministic checks in `runner.py`. The console is a *viewer*: it renders what
already happened. So `ReadOnlyDb` exposes `query` and nothing else — there is
deliberately no `execute` here for a future "just one small UPDATE" to reach
for.

The one exception is argued, not accidental. The learning loop only improves
when people give verdicts, and "run this SQL statement" is a review workflow
nobody uses. `VerdictWriter` below records a human verdict on an episode. It is
the same act as the SUBMIT_FEEDBACK call in every alert email, it is what
`reflect.py` already treats as ground truth, and it is the only thing a human
was ever meant to write. It is one statement, defined in this file, with no SQL
supplied by a caller. It cannot alert, and it cannot mute directly: a NOISE
verdict leads to a mute only through the reflection pass, exactly as it does
when submitted any other way.

Anything beyond that — editing a suppression, changing a lesson, acting on an
advisor recommendation — is a different argument and needs to be made here
first.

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

from snow_core.db import connect
from snow_gent.config import Config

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
        return self._run(sql, params, fetch=True)

    def _run(self, sql: str, params: dict[str, Any] | None, *, fetch: bool) -> Any:
        """Run one statement under the lock. Returns rows, or the row count.

        Private on purpose. `query` is the public read path; the only caller
        that passes `fetch=False` is `VerdictWriter`, with a statement defined
        in this file.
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
                        return cur.fetchall() if fetch else cur.rowcount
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


VALID_VERDICTS = ("USEFUL", "NOISE", "MISSED", "WRONG_SEVERITY")

# The single write the console can make. Three properties are built into the
# statement itself rather than left to the caller:
#   - it only inserts into FEEDBACK;
#   - it inserts nothing for an episode that does not exist;
#   - it inserts nothing for an episode that already has a verdict.
# The last one makes the retry in `_run` safe (a second attempt after a
# successful first is a no-op) and stops a double-click from being scored
# twice by credit assignment.
_RECORD_VERDICT = """
    INSERT INTO {feedback} (FEEDBACK_ID, EPISODE_ID, VERDICT, NOTE, SUBMITTED_BY)
    SELECT %(fid)s, %(eid)s, %(verdict)s, %(note)s,
           COALESCE(NULLIF(%(by)s, ''), CURRENT_USER())
    FROM (SELECT 1 AS ONE_ROW)
    WHERE EXISTS (SELECT 1 FROM {episodes} WHERE EPISODE_ID = %(eid)s)
      AND NOT EXISTS (SELECT 1 FROM {feedback} WHERE EPISODE_ID = %(eid)s)
"""


class VerdictWriter:
    """Records a human verdict on an episode. That is all it can do."""

    def __init__(self, db: ReadOnlyDb, cfg: Config) -> None:
        self._db = db
        self._sql = _RECORD_VERDICT.format(
            feedback=cfg.table("FEEDBACK"), episodes=cfg.table("EPISODES")
        )

    def record(
        self, feedback_id: str, episode_id: str, verdict: str, note: str, submitted_by: str
    ) -> bool:
        """Insert the verdict. False if nothing was written.

        Nothing is written when the episode does not exist or has already been
        reviewed; the caller works out which and tells the user.
        """
        verdict = verdict.strip().upper()
        if verdict not in VALID_VERDICTS:
            raise ValueError(f"verdict must be one of {list(VALID_VERDICTS)}")
        inserted = self._db._run(
            self._sql,
            {
                "fid": feedback_id,
                "eid": episode_id,
                "verdict": verdict,
                "note": note[:4000],
                "by": submitted_by[:200],
            },
            fetch=False,
        )
        return bool(inserted)
