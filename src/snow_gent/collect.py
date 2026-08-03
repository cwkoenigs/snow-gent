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
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from .config import Config
from .db import Db
from .fingerprint import fingerprint

log = logging.getLogger(__name__)

MAX_SAMPLES_PER_GROUP = 3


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
        fp = fingerprint(source, message, scope=scope)
        ts = _as_datetime(row.get("ts"))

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
        ORDER BY TIMESTAMP DESC
        LIMIT 2000
    """
    rows = db.query(sql, {"start": start, "end": end})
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
                RESULT_LIMIT         => 1000
            )
        )
        WHERE ERROR_CODE IS NOT NULL
        ORDER BY END_TIME DESC
    """
    rows = db.query(sql, {"start": start, "end": end})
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
    sql = """
        SELECT
            COMPLETED_TIME  AS TS,
            NAME            AS TASK_NAME,
            DATABASE_NAME   AS DB_NAME,
            SCHEMA_NAME     AS SCHEMA_NAME,
            ERROR_CODE      AS ERROR_CODE,
            ERROR_MESSAGE   AS MESSAGE,
            QUERY_ID        AS QUERY_ID,
            ROOT_TASK_ID    AS ROOT_TASK_ID,
            ATTEMPT_NUMBER  AS ATTEMPT_NUMBER
        FROM TABLE(
            INFORMATION_SCHEMA.TASK_HISTORY(
                SCHEDULED_TIME_RANGE_START => %(start)s::TIMESTAMP_LTZ,
                SCHEDULED_TIME_RANGE_END   => %(end)s::TIMESTAMP_LTZ,
                RESULT_LIMIT               => 500
            )
        )
        WHERE STATE = 'FAILED'
        ORDER BY COMPLETED_TIME DESC
    """
    rows = db.query(sql, {"start": start, "end": end})
    return [
        {
            "source": "task_history",
            "ts": r["TS"],
            "message": r["MESSAGE"] or f"Task {r['TASK_NAME']} failed",
            # A task failure is inherently scoped to the task.
            "scope": f"{r['DB_NAME']}.{r['SCHEMA_NAME']}.{r['TASK_NAME']}",
            "task_name": r["TASK_NAME"],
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
