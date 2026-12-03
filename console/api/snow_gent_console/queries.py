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


# --------------------------------------------------------------------------
# Review: episodes awaiting, or carrying, a human verdict
# --------------------------------------------------------------------------

EPISODE_FILTERS = {
    # Each value is a fixed SQL fragment. The filter name comes from the
    # browser; the SQL never does.
    "needs_review": "f.VERDICT IS NULL AND e.ACTION = 'ALERTED'",
    "alerted": "e.ACTION = 'ALERTED'",
    "watched": "e.ACTION = 'WATCHED'",
    "suppressed": "e.ACTION = 'SUPPRESSED'",
    "reviewed": "f.VERDICT IS NOT NULL",
    "all": "TRUE",
}


def episodes(
    db: ReadOnlyDb, cfg: Config, hours: int, which: str = "needs_review", limit: int = 100
) -> list[dict]:
    """Triage decisions, newest first, with any verdict already given.

    Episodes written by an active suppression are left out: one is recorded
    every cycle for every muted signature, no decision was made in them, and
    they would bury the handful a person should actually look at.
    """
    condition = EPISODE_FILTERS.get(which, EPISODE_FILTERS["needs_review"])
    return db.query(
        f"""
        SELECT
            e.EPISODE_ID, e.CREATED_AT, e.FINGERPRINT, e.SOURCE, e.SEVERITY, e.ACTION,
            e.TITLE, e.SUMMARY, e.LIKELY_CAUSE, e.CONFIDENCE, e.OCCURRENCES,
            ARRAY_SIZE(e.LESSONS_USED)                       AS LESSONS_APPLIED,
            COALESCE(e.EVIDENCE:degraded::BOOLEAN, FALSE)    AS DEGRADED,
            f.VERDICT, f.NOTE AS VERDICT_NOTE, f.SUBMITTED_BY AS REVIEWED_BY,
            f.CREATED_AT AS REVIEWED_AT
        FROM {cfg.table('EPISODES')} e
        LEFT JOIN {cfg.table('FEEDBACK')} f ON f.EPISODE_ID = e.EPISODE_ID
        WHERE e.CREATED_AT > DATEADD('hour', %(back)s, SYSDATE())
          AND e.EVIDENCE:suppression IS NULL
          AND {condition}
        QUALIFY ROW_NUMBER() OVER (PARTITION BY e.EPISODE_ID ORDER BY f.CREATED_AT DESC) = 1
        ORDER BY e.CREATED_AT DESC
        LIMIT {int(limit)}
        """,
        _window(hours),
    )


def episode_review_state(db: ReadOnlyDb, cfg: Config, episode_id: str) -> dict:
    """Does this episode exist, and has it been reviewed? One row, always."""
    rows = db.query(
        f"""
        SELECT
            (SELECT COUNT(*) FROM {cfg.table('EPISODES')} WHERE EPISODE_ID = %(id)s) AS EPISODES,
            (SELECT COUNT(*) FROM {cfg.table('FEEDBACK')} WHERE EPISODE_ID = %(id)s) AS VERDICTS
        """,
        {"id": episode_id},
    )
    return rows[0] if rows else {"EPISODES": 0, "VERDICTS": 0}


# --------------------------------------------------------------------------
# Lessons: what the agent has learned, and how each lesson has held up
# --------------------------------------------------------------------------


def lessons(db: ReadOnlyDb, cfg: Config, limit: int = 300) -> list[dict]:
    return db.query(
        f"""
        SELECT
            LESSON_ID, KIND, PATTERN, LESSON, RATIONALE, SOURCE,
            EFFECTIVE_CONFIDENCE, HIT_COUNT, WIN_COUNT, LOSS_COUNT,
            ACTIVE, CREATED_AT, UPDATED_AT
        FROM {cfg.table('LESSONS_SCORED')}
        ORDER BY ACTIVE DESC, EFFECTIVE_CONFIDENCE DESC, UPDATED_AT DESC
        LIMIT {int(limit)}
        """
    )


def feedback_backlog(db: ReadOnlyDb, cfg: Config) -> dict:
    """Verdicts given but not yet folded into lessons by a reflection pass."""
    rows = db.query(
        f"""
        SELECT COUNT_IF(PROCESSED_AT IS NULL) AS PENDING_VERDICTS,
               COUNT(*)                       AS TOTAL_VERDICTS,
               MAX(PROCESSED_AT)              AS LAST_REFLECTED_AT
        FROM {cfg.table('FEEDBACK')}
        """
    )
    return rows[0] if rows else {}


# --------------------------------------------------------------------------
# Advisor: the job map, and what the sizing learner suggests
#
# The advisor is a separate piece with its own schema. The console knows only
# where its tables are (`advisor_fqn`) and what columns they have — it imports
# nothing from the advisor, so either can change without the other noticing
# anything but the table contract.
# --------------------------------------------------------------------------


def advisor_last_pass(db: ReadOnlyDb, advisor_fqn: str) -> dict:
    rows = db.query(
        f"""
        SELECT PASS_ID, STARTED_AT, FINISHED_AT, STATUS, RUNS_USED, JOBS_SEEN,
               RECOMMENDATIONS, CHANGES, EXPERIMENTS, NOISE_SIGMA,
               TIME_VALUE_CREDITS_PER_HOUR, MAX_SIZE, ERROR
        FROM {advisor_fqn}.ADVISOR_PASSES
        ORDER BY STARTED_AT DESC
        LIMIT 1
        """
    )
    return rows[0] if rows else {}


def advisor_recommendations(db: ReadOnlyDb, advisor_fqn: str, limit: int = 500) -> list[dict]:
    """The newest recommendation per job. Changes first, then trials, then keeps."""
    return db.query(
        f"""
        SELECT PROJECT, JOB, ENV, WAREHOUSE_NAME, KIND, CURRENT_SIZE, RECOMMENDED_SIZE,
               EXPLORE_SIZE, SAVING_FRACTION, CURRENT_SECONDS, RECOMMENDED_SECONDS,
               CURRENT_CREDITS, RECOMMENDED_CREDITS, RUNS_OBSERVED, RATIONALE,
               ESTIMATES, CREATED_AT
        FROM {advisor_fqn}.ADVISOR_LATEST_RECOMMENDATIONS
        ORDER BY IFF(KIND = 'CHANGE', 0, IFF(EXPLORE_SIZE IS NOT NULL, 1, 2)),
                 SAVING_FRACTION DESC, PROJECT, JOB
        LIMIT {int(limit)}
        """
    )


def advisor_projects(db: ReadOnlyDb, advisor_fqn: str) -> list[dict]:
    """One row per project: how much it runs and what it runs on."""
    return db.query(
        f"""
        SELECT PROJECT,
               COUNT(DISTINCT JOB)             AS JOBS,
               COUNT(DISTINCT WAREHOUSE_NAME)  AS WAREHOUSES,
               COUNT(*)                        AS RUNS,
               SUM(EXECUTION_SECONDS)          AS EXECUTION_SECONDS,
               SUM(BYTES_SCANNED) / POWER(1024, 3) AS GB_SCANNED,
               COUNT_IF(FAILED_QUERIES > 0)    AS RUNS_WITH_FAILURES,
               MAX(FINISHED_AT)                AS LAST_RUN_AT
        FROM {advisor_fqn}.ADVISOR_JOB_RUNS
        WHERE FINISHED_AT > DATEADD('day', -30, CURRENT_TIMESTAMP())
        GROUP BY PROJECT
        ORDER BY EXECUTION_SECONDS DESC
        LIMIT 200
        """
    )


def advisor_footprint(
    db: ReadOnlyDb, advisor_fqn: str, project: str, limit: int = 500
) -> list[dict]:
    """Everything one project touched. Reads the snapshot the advisor pass
    refreshes, not the live view: the view scans a month of account history,
    which is no query to run from a dashboard."""
    return db.query(
        f"""
        SELECT JOB, ENV, OBJECT_DOMAIN, OBJECT_NAME, DIRECTION, QUERIES, FIRST_SEEN, LAST_SEEN
        FROM {advisor_fqn}.ADVISOR_FOOTPRINT
        WHERE PROJECT = %(project)s
        ORDER BY OBJECT_DOMAIN, OBJECT_NAME, DIRECTION
        LIMIT {int(limit)}
        """,
        {"project": project},
    )
