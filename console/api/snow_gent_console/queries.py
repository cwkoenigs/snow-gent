"""The console's SQL, in one place.

Every statement here is a SELECT against the agent's own state tables, and the
time window always arrives as a bind parameter rather than string interpolation.
Timestamps are compared against `SYSDATE()` because the state tables are
TIMESTAMP_NTZ defaulted from `SYSDATE()` — mixing in `CURRENT_TIMESTAMP()` would
silently shift every window by the session timezone offset.
"""

from __future__ import annotations

from typing import Any

from snow_gent.config import Config

from .conn import ReadOnlyDb


def _window(hours: int) -> dict[str, Any]:
    # DATEADD takes the negative; binding it pre-negated keeps the SQL free of
    # a "-%(hours)s" that reads like arithmetic on untrusted input.
    return {"back": -abs(hours)}


def runs(db: ReadOnlyDb, cfg: Config, hours: int) -> list[dict]:
    """One row per monitoring cycle, oldest first so the series plots directly."""
    return db.query(
        f"""
        SELECT
            RUN_ID,
            STARTED_AT,
            FINISHED_AT,
            STATUS,
            DATEDIFF('millisecond', STARTED_AT, FINISHED_AT) AS DURATION_MS,
            GROUPS_CONSIDERED,
            ALERTS_SENT,
            ITERATIONS,
            MODEL,
            ERROR
        FROM {cfg.table('AGENT_RUNS')}
        WHERE STARTED_AT > DATEADD('hour', %(back)s, SYSDATE())
        ORDER BY STARTED_AT
        """,
        _window(hours),
    )


def totals(db: ReadOnlyDb, cfg: Config, hours: int) -> dict:
    """Headline counters for the window."""
    rows = db.query(
        f"""
        SELECT
            COUNT(*)                                              AS TOTAL_RUNS,
            COUNT_IF(STATUS = 'FAILED')                           AS FAILED_RUNS,
            COALESCE(SUM(ALERTS_SENT), 0)                         AS ALERTS_SENT,
            COALESCE(SUM(GROUPS_CONSIDERED), 0)                   AS GROUPS_CONSIDERED,
            MAX(STARTED_AT)                                       AS LAST_RUN_AT,
            AVG(DATEDIFF('millisecond', STARTED_AT, FINISHED_AT)) AS AVG_DURATION_MS,
            MAX(DATEDIFF('millisecond', STARTED_AT, FINISHED_AT)) AS MAX_DURATION_MS
        FROM {cfg.table('AGENT_RUNS')}
        WHERE STARTED_AT > DATEADD('hour', %(back)s, SYSDATE())
        """,
        _window(hours),
    )
    return rows[0] if rows else {}


def alert_delivery(db: ReadOnlyDb, cfg: Config, hours: int) -> dict:
    """What happened to each alert the agent decided to send.

    AGENT_RUNS.ALERTS_SENT counts *decisions* to alert. It is the same number
    whether the mail went out, the send failed, or the agent was in dry run —
    so on its own it reads "12 alerts sent" over a broken integration.
    """
    rows = db.query(
        f"""
        SELECT
            COUNT_IF(STATUS = 'SENT')    AS ALERTS_DELIVERED,
            COUNT_IF(STATUS = 'FAILED')  AS ALERTS_UNDELIVERED,
            COUNT_IF(STATUS = 'DRY_RUN') AS ALERTS_DRY_RUN
        FROM {cfg.table('ALERTS')}
        WHERE SENT_AT > DATEADD('hour', %(back)s, SYSDATE())
        """,
        _window(hours),
    )
    return rows[0] if rows else {}


def episode_mix(db: ReadOnlyDb, cfg: Config, hours: int) -> list[dict]:
    """Severity x action breakdown — what the agent decided, and how it acted."""
    return db.query(
        f"""
        SELECT
            COALESCE(SEVERITY, 'UNKNOWN') AS SEVERITY,
            COALESCE(ACTION, 'UNKNOWN')   AS ACTION,
            COUNT(*)                      AS N
        FROM {cfg.table('EPISODES')}
        WHERE CREATED_AT > DATEADD('hour', %(back)s, SYSDATE())
        GROUP BY 1, 2
        """,
        _window(hours),
    )


def recent_alerts(db: ReadOnlyDb, cfg: Config, hours: int, limit: int = 50) -> list[dict]:
    """Notifications actually emitted, newest first."""
    return db.query(
        f"""
        SELECT
            ALERT_ID, EPISODE_ID, FINGERPRINT, SEVERITY,
            SUBJECT, RECIPIENTS, STATUS, ERROR, SENT_AT
        FROM {cfg.table('ALERTS')}
        WHERE SENT_AT > DATEADD('hour', %(back)s, SYSDATE())
        ORDER BY SENT_AT DESC
        LIMIT {int(limit)}
        """,
        _window(hours),
    )


def failures(db: ReadOnlyDb, cfg: Config, hours: int, limit: int = 20) -> list[dict]:
    """Cycles that raised. This is the list an operator actually acts on."""
    return db.query(
        f"""
        SELECT RUN_ID, STARTED_AT, FINISHED_AT, ERROR
        FROM {cfg.table('AGENT_RUNS')}
        WHERE STARTED_AT > DATEADD('hour', %(back)s, SYSDATE())
          AND STATUS = 'FAILED'
        ORDER BY STARTED_AT DESC
        LIMIT {int(limit)}
        """,
        _window(hours),
    )


def active_suppressions(db: ReadOnlyDb, cfg: Config) -> list[dict]:
    """Fingerprints currently muted.

    Worth surfacing prominently: a suppressed fingerprint short-circuits before
    inference, so anything on this list is invisible to the rest of the
    dashboard. An operator looking at a quiet chart should be able to see how
    much of that quiet was bought by muting.
    """
    return db.query(
        f"""
        SELECT
            FINGERPRINT, REASON, SUPPRESS_UNTIL, CREATED_BY, CREATED_AT,
            (SUPPRESS_UNTIL IS NULL) AS IS_INDEFINITE
        FROM {cfg.table('SUPPRESSIONS')}
        WHERE SUPPRESS_UNTIL IS NULL OR SUPPRESS_UNTIL > SYSDATE()
        ORDER BY IS_INDEFINITE DESC, CREATED_AT DESC
        LIMIT 100
        """
    )
