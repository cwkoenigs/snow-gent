"""Signal collection.

Pulls raw failures from each enabled source and groups them into fingerprinted
`SignalGroup`s. This stage is entirely deterministic — no model involved. The
agent receives a short list of groups with counts and samples, which is what
keeps a busy window from becoming a 200k-token prompt.

A note on freshness: this reads INFORMATION_SCHEMA.QUERY_HISTORY and
TASK_HISTORY, not the ACCOUNT_USAGE views. ACCOUNT_USAGE lags by up to ~45
minutes, which is useless for alerting; the INFORMATION_SCHEMA table functions
are near real-time. The trade-off is a shorter retention window and a row cap,
both of which are fine for a 15-minute polling loop.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from snow_core.db import QUERY_TAG, Db

from .config import Config
from .fingerprint import fingerprint

log = logging.getLogger(__name__)

MAX_SAMPLES_PER_GROUP = 3

# Sample records travel into the triage prompt and into EPISODES.EVIDENCE. One
# multi-megabyte stack trace would otherwise blow the context on every cycle it
# stays in the window, so the model call fails and that error is never triaged.
MAX_SAMPLE_FIELD_CHARS = 4000

# How far back a cycle will reach to cover a gap left by a slow or failed
# predecessor (see `catch_up_window`). Bounded so that restarting after a long
# outage produces one larger cycle, not a re-read of the whole week.
MAX_CATCH_UP = timedelta(hours=6)


@dataclass
class SignalGroup:
    """One distinct error, with everything the agent needs to judge it."""

    fingerprint: str
    source: str
    scope: str
    sample_message: str
    occurrences: int
    first_seen: datetime
    last_seen: datetime
    samples: list[dict[str, Any]] = field(default_factory=list)

    def to_brief(self) -> dict[str, Any]:
        """Compact representation for the prompt. Long fields are truncated."""
        return {
            "fingerprint": self.fingerprint,
            "source": self.source,
            "scope": self.scope,
            "occurrences": self.occurrences,
            "first_seen": self.first_seen.isoformat(),
            "last_seen": self.last_seen.isoformat(),
            "message": self.sample_message[:1500],
        }


def collect(db: Db, cfg: Config, window_start: datetime, window_end: datetime) -> list[SignalGroup]:
    """Run every enabled collector and merge the results."""
    groups: dict[str, SignalGroup] = {}
    for source in cfg.sources:
        collector = _COLLECTORS[source]
        try:
            rows = collector(db, cfg, window_start, window_end)
        except Exception:  # noqa: BLE001 - one broken source must not blind the others
            log.exception("collector %s failed; continuing with remaining sources", source)
            continue
        log.info("collector %s returned %d rows", source, len(rows))
        _merge(groups, rows)

    ordered = sorted(groups.values(), key=lambda g: (-g.occurrences, g.last_seen))
    log.info("collected %d distinct signal groups", len(ordered))
    return ordered


def _merge(groups: dict[str, SignalGroup], rows: list[dict[str, Any]]) -> None:
    for row in rows:
        message = (row.get("message") or "").strip()
        if not message:
            continue
        source = row["source"]
        scope = row.get("scope") or ""
        # Fingerprint the full message, then clip what is stored. Clipping
        # first could cut through a quoted literal and change the normalised
        # head — and with it the signature every suppression is keyed on.
        fp = fingerprint(source, message, scope=scope)
        ts = _as_datetime(row.get("ts"))
        row = _clip_sample(row)
        message = row["message"]

        existing = groups.get(fp)
        if existing is None:
            groups[fp] = SignalGroup(
                fingerprint=fp,
                source=source,
                scope=scope,
                sample_message=message,
                occurrences=1,
                first_seen=ts,
                last_seen=ts,
                samples=[row],
            )
        else:
            existing.occurrences += 1
            existing.first_seen = min(existing.first_seen, ts)
            existing.last_seen = max(existing.last_seen, ts)
            if len(existing.samples) < MAX_SAMPLES_PER_GROUP:
                existing.samples.append(row)


def _clip_sample(row: dict[str, Any]) -> dict[str, Any]:
    """Bound every text field of a sample record."""
    clipped: dict[str, Any] = {}
    for key, value in row.items():
        if isinstance(value, str) and len(value) > MAX_SAMPLE_FIELD_CHARS:
            dropped = len(value) - MAX_SAMPLE_FIELD_CHARS
            value = f"{value[:MAX_SAMPLE_FIELD_CHARS]}... [{dropped} chars truncated]"
        clipped[key] = value
    clipped["message"] = (clipped.get("message") or "").strip()
    return clipped


def _as_datetime(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    return datetime.now(UTC)


# --------------------------------------------------------------------------
# Collectors
# --------------------------------------------------------------------------


def _collect_event_table(
    db: Db, cfg: Config, start: datetime, end: datetime
) -> list[dict[str, Any]]:
    params: dict[str, Any] = {"start": start, "end": end}

    # The agent's own container logs are exported to this same event table.
    # Reading them back means a failed cycle logs an error, the next cycle
    # triages that error, and the agent ends up paging about itself — the
    # loudest possible source of noise, and one that grows when it is already
    # struggling. Its own health is what AGENT_RUNS and the console are for.
    # SPCS sets SNOWFLAKE_SERVICE_NAME in the container; locally it is unset
    # and nothing is excluded.
    own_service = os.environ.get("SNOWFLAKE_SERVICE_NAME", "").strip()
    exclude_self = ""
    if own_service:
        exclude_self = (
            'AND UPPER(COALESCE(RESOURCE_ATTRIBUTES:"snow.service.name"::STRING, \'\')) '
            "<> UPPER(%(own_service)s)"
        )
        params["own_service"] = own_service

    sql = f"""
        SELECT
            TIMESTAMP                                          AS TS,
            RECORD:severity_text::STRING                       AS SEVERITY,
            VALUE::STRING                                      AS MESSAGE,
            COALESCE(
                RESOURCE_ATTRIBUTES:"snow.executable.name"::STRING,
                RESOURCE_ATTRIBUTES:"snow.service.name"::STRING,
                SCOPE:name::STRING,
                'unknown'
            )                                                  AS SCOPE_NAME,
            RESOURCE_ATTRIBUTES:"snow.database.name"::STRING    AS DB_NAME,
            RESOURCE_ATTRIBUTES:"snow.schema.name"::STRING      AS SCHEMA_NAME
        FROM {cfg.event_table}
        WHERE RECORD_TYPE = 'LOG'
          AND TIMESTAMP >= %(start)s
          AND TIMESTAMP <  %(end)s
          AND UPPER(RECORD:severity_text::STRING) IN ('ERROR', 'FATAL')
          {exclude_self}
        ORDER BY TIMESTAMP DESC
        LIMIT 2000
    """
    rows = db.query(sql, params)
    return [
        {
            "source": "event_table",
            "ts": r["TS"],
            "message": r["MESSAGE"],
            "scope": r["SCOPE_NAME"],
            "severity_hint": r["SEVERITY"],
            "database": r["DB_NAME"],
            "schema": r["SCHEMA_NAME"],
        }
        for r in rows
    ]


def _collect_query_history(
    db: Db, cfg: Config, start: datetime, end: datetime
) -> list[dict[str, Any]]:
    sql = """
        SELECT
            END_TIME       AS TS,
            ERROR_CODE     AS ERROR_CODE,
            ERROR_MESSAGE  AS MESSAGE,
            QUERY_ID       AS QUERY_ID,
            USER_NAME      AS USER_NAME,
            ROLE_NAME      AS ROLE_NAME,
            WAREHOUSE_NAME AS WAREHOUSE_NAME,
            DATABASE_NAME  AS DB_NAME,
            SCHEMA_NAME    AS SCHEMA_NAME,
            LEFT(QUERY_TEXT, 500) AS QUERY_TEXT
        FROM TABLE(
            INFORMATION_SCHEMA.QUERY_HISTORY(
                END_TIME_RANGE_START => %(start)s::TIMESTAMP_LTZ,
                END_TIME_RANGE_END   => %(end)s::TIMESTAMP_LTZ,
                -- The maximum the function allows. RESULT_LIMIT is applied to
                -- all queries before the WHERE below sees them, so a smaller
                -- number silently drops failures on an account that runs more
                -- than that many statements per window.
                RESULT_LIMIT         => 10000
            )
        )
        WHERE ERROR_CODE IS NOT NULL
          -- Leave out statements issued by the agent itself. A query the
          -- model wrote badly fails, lands here, and would be triaged next
          -- cycle by a model that may write another bad query about it.
          -- Matched on tag AND user so nobody else can hide failures by
          -- borrowing the tag.
          AND NOT (COALESCE(QUERY_TAG, '') = %(tag)s AND USER_NAME = CURRENT_USER())
        ORDER BY END_TIME DESC
        LIMIT 1000
    """
    rows = db.query(sql, {"start": start, "end": end, "tag": QUERY_TAG})
    return [
        {
            "source": "query_history",
            "ts": r["TS"],
            "message": r["MESSAGE"],
            # Scope on error code + warehouse: the same message from different
            # warehouses is usually a different operational problem.
            "scope": f"{r['ERROR_CODE']}|{r['WAREHOUSE_NAME'] or '-'}",
            "error_code": r["ERROR_CODE"],
            "query_id": r["QUERY_ID"],
            "user": r["USER_NAME"],
            "role": r["ROLE_NAME"],
            "warehouse": r["WAREHOUSE_NAME"],
            "database": r["DB_NAME"],
            "schema": r["SCHEMA_NAME"],
            "query_text": r["QUERY_TEXT"],
        }
        for r in rows
    ]


def _collect_task_history(
    db: Db, cfg: Config, start: datetime, end: datetime
) -> list[dict[str, Any]]:
    # TASK_HISTORY can only be ranged on *scheduled* time, but a failure
    # belongs to the window it *completed* in. A task scheduled at 01:00 that
    # fails at 01:40 is outside a 15-minute scheduled-time window at every
    # cycle: still EXECUTING while its start is in range, out of range by the
    # time it is FAILED. So range wide on scheduled time and filter on
    # completion — long-running tasks are exactly the ones worth hearing about.
    scheduled_from = start - timedelta(hours=24)
    sql = """
        SELECT
            COMPLETED_TIME  AS TS,
            NAME            AS TASK_NAME,
            DATABASE_NAME   AS DB_NAME,
            SCHEMA_NAME     AS SCHEMA_NAME,
            STATE           AS STATE,
            ERROR_CODE      AS ERROR_CODE,
            ERROR_MESSAGE   AS MESSAGE,
            QUERY_ID        AS QUERY_ID,
            ROOT_TASK_ID    AS ROOT_TASK_ID,
            ATTEMPT_NUMBER  AS ATTEMPT_NUMBER
        FROM TABLE(
            INFORMATION_SCHEMA.TASK_HISTORY(
                SCHEDULED_TIME_RANGE_START => %(scheduled_from)s::TIMESTAMP_LTZ,
                SCHEDULED_TIME_RANGE_END   => %(end)s::TIMESTAMP_LTZ,
                RESULT_LIMIT               => 10000,
                -- Filtered server-side, so RESULT_LIMIT counts failures rather
                -- than being spent on successful runs.
                ERROR_ONLY                 => TRUE
            )
        )
        -- FAILED_AND_AUTO_SUSPENDED is the state that matters most: the task
        -- hit SUSPEND_TASK_AFTER_NUM_FAILURES and will not run again until a
        -- human resumes it.
        WHERE STATE IN ('FAILED', 'FAILED_AND_AUTO_SUSPENDED')
          AND COMPLETED_TIME >= %(start)s::TIMESTAMP_LTZ
          AND COMPLETED_TIME <  %(end)s::TIMESTAMP_LTZ
        ORDER BY COMPLETED_TIME DESC
        LIMIT 500
    """
    rows = db.query(sql, {"scheduled_from": scheduled_from, "start": start, "end": end})
    return [
        {
            "source": "task_history",
            "ts": r["TS"],
            "message": r["MESSAGE"] or f"Task {r['TASK_NAME']} failed",
            # A task failure is inherently scoped to the task.
            "scope": f"{r['DB_NAME']}.{r['SCHEMA_NAME']}.{r['TASK_NAME']}",
            "task_name": r["TASK_NAME"],
            "state": r.get("STATE"),
            "error_code": r["ERROR_CODE"],
            "query_id": r["QUERY_ID"],
            "root_task_id": r["ROOT_TASK_ID"],
            "attempt": r["ATTEMPT_NUMBER"],
        }
        for r in rows
    ]


_COLLECTORS = {
    "event_table": _collect_event_table,
    "query_history": _collect_query_history,
    "task_history": _collect_task_history,
}


def default_window(cfg: Config, now: datetime | None = None) -> tuple[datetime, datetime]:
    end = now or datetime.now(UTC)
    return end - timedelta(minutes=cfg.lookback_minutes), end


def catch_up_window(
    cfg: Config, end: datetime, seconds_since_last_ok: float | None
) -> tuple[datetime, datetime]:
    """The window for a cycle ending at `end`, widened to cover any gap.

    The lookback overlap only guarantees coverage while cycles run on time.
    When one takes longer than the lookback, or the service is down for a
    while, the stretch between the last completed window and the start of the
    next would otherwise never be read — and a monitor that silently skips the
    period in which it was itself in trouble is skipping the wrong period.

    `seconds_since_last_ok` is how long ago the last successful cycle's window
    ended (None when there has never been one). The window reaches back that
    far, never less than the configured lookback and never more than
    MAX_CATCH_UP.
    """
    lookback = timedelta(minutes=cfg.lookback_minutes)
    if seconds_since_last_ok is None or seconds_since_last_ok <= lookback.total_seconds():
        return end - lookback, end
    reach = min(timedelta(seconds=seconds_since_last_ok), max(MAX_CATCH_UP, lookback))
    return end - reach, end
