"""Everything the advisor reads from and writes to Snowflake.

Reads: SNOWFLAKE.ACCOUNT_USAGE.QUERY_HISTORY, for statements carrying the job
tag. ACCOUNT_USAGE rather than the INFORMATION_SCHEMA functions the alerting
collectors use, because the trade-off is the opposite one: this needs months of
history and does not care about a 45-minute lag.

Writes: ADVISOR_JOB_RUNS, ADVISOR_PASSES, ADVISOR_RECOMMENDATIONS and
ADVISOR_FOOTPRINT. Those tables, in the advisor's own schema, are the complete
list. There is no method here that alters a warehouse, and adding one is not a
small change — it is the point at which recommendations become actions, and it
needs a deterministic gate in front of it before any model output reaches it.
"""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any

from snow_core.db import Db

from .config import AdvisorConfig
from .sizing import Observation, Recommendation, size_index

log = logging.getLogger(__name__)

# How long after a run's last statement before it is ingested. Longer than
# ACCOUNT_USAGE's lag, so a run is read once it is complete rather than in
# pieces.
SETTLE_HOURS = 3

# How much history the model is rebuilt from. Old enough to cover monthly jobs;
# short enough that a job which changed character is not held to its past.
HISTORY_DAYS = 90

# Hard bound on rows pulled into memory for one fit.
MAX_RUNS = 300_000

JobKey = tuple[str, str, str, str]   # project, job, env, warehouse


class AdvisorStore:
    def __init__(self, db: Db, cfg: AdvisorConfig) -> None:
        self.db = db
        self.cfg = cfg

    # -- reading query history ---------------------------------------------

    def ingest(self, days: int) -> None:
        """Fold tagged statements from the last `days` into ADVISOR_JOB_RUNS.

        Idempotent: a run already recorded is left alone unless more of its
        statements have since appeared.
        """
        self.db.execute(
            f"""
            MERGE INTO {self.cfg.table("ADVISOR_JOB_RUNS")} t
            USING (
                SELECT
                    TAG:project::STRING               AS PROJECT,
                    TAG:job::STRING                   AS JOB,
                    COALESCE(TAG:env::STRING, '')     AS ENV,
                    TAG:run_id::STRING                AS RUN_ID,
                    WAREHOUSE_NAME,
                    WAREHOUSE_SIZE,
                    MIN(START_TIME)                   AS STARTED_AT,
                    MAX(END_TIME)                     AS FINISHED_AT,
                    COUNT(*)                          AS QUERIES,
                    COUNT_IF(ERROR_CODE IS NOT NULL)  AS FAILED_QUERIES,
                    SUM(COALESCE(EXECUTION_TIME, 0)) / 1000 AS EXECUTION_SECONDS,
                    SUM(COALESCE(QUEUED_OVERLOAD_TIME, 0)
                        + COALESCE(QUEUED_PROVISIONING_TIME, 0)) / 1000 AS QUEUED_SECONDS,
                    SUM(COALESCE(BYTES_SCANNED, 0))   AS BYTES_SCANNED,
                    SUM(COALESCE(BYTES_SPILLED_TO_LOCAL_STORAGE, 0))  AS BYTES_SPILLED_LOCAL,
                    SUM(COALESCE(BYTES_SPILLED_TO_REMOTE_STORAGE, 0)) AS BYTES_SPILLED_REMOTE
                FROM (
                    SELECT q.*, TRY_PARSE_JSON(q.QUERY_TAG) AS TAG
                    FROM SNOWFLAKE.ACCOUNT_USAGE.QUERY_HISTORY q
                    WHERE q.END_TIME >= DATEADD('day', -%(days)s, CURRENT_TIMESTAMP())
                      AND q.WAREHOUSE_NAME IS NOT NULL
                      AND q.WAREHOUSE_SIZE IS NOT NULL
                      -- Cheap prefilter: only JSON tags can satisfy the contract.
                      AND LEFT(q.QUERY_TAG, 1) = '{{'
                )
                WHERE TAG:project IS NOT NULL
                  AND TAG:job     IS NOT NULL
                  AND TAG:run_id  IS NOT NULL
                GROUP BY 1, 2, 3, 4, 5, 6
                HAVING MAX(END_TIME) < DATEADD('hour', -%(settle)s, CURRENT_TIMESTAMP())
            ) s
              ON  t.PROJECT = s.PROJECT AND t.JOB = s.JOB AND t.ENV = s.ENV
              AND t.RUN_ID = s.RUN_ID
              AND t.WAREHOUSE_NAME = s.WAREHOUSE_NAME
              AND t.WAREHOUSE_SIZE = s.WAREHOUSE_SIZE
            WHEN MATCHED AND s.QUERIES > t.QUERIES THEN UPDATE SET
                STARTED_AT = s.STARTED_AT, FINISHED_AT = s.FINISHED_AT,
                QUERIES = s.QUERIES, FAILED_QUERIES = s.FAILED_QUERIES,
                EXECUTION_SECONDS = s.EXECUTION_SECONDS, QUEUED_SECONDS = s.QUEUED_SECONDS,
                BYTES_SCANNED = s.BYTES_SCANNED,
                BYTES_SPILLED_LOCAL = s.BYTES_SPILLED_LOCAL,
                BYTES_SPILLED_REMOTE = s.BYTES_SPILLED_REMOTE
            WHEN NOT MATCHED THEN INSERT (
                PROJECT, JOB, ENV, RUN_ID, WAREHOUSE_NAME, WAREHOUSE_SIZE,
                STARTED_AT, FINISHED_AT, QUERIES, FAILED_QUERIES,
                EXECUTION_SECONDS, QUEUED_SECONDS, BYTES_SCANNED,
                BYTES_SPILLED_LOCAL, BYTES_SPILLED_REMOTE
            ) VALUES (
                s.PROJECT, s.JOB, s.ENV, s.RUN_ID, s.WAREHOUSE_NAME, s.WAREHOUSE_SIZE,
                s.STARTED_AT, s.FINISHED_AT, s.QUERIES, s.FAILED_QUERIES,
                s.EXECUTION_SECONDS, s.QUEUED_SECONDS, s.BYTES_SCANNED,
                s.BYTES_SPILLED_LOCAL, s.BYTES_SPILLED_REMOTE
            )
            """,
            {"days": int(days), "settle": SETTLE_HOURS},
        )

    def load_runs(self) -> tuple[list[Observation], dict[str, JobKey]]:
        """The run log, oldest first, as observations the model can learn from.

        Runs with a failed statement are left out: how long a job took to
        fail says nothing about how long it takes to succeed.
        """
        rows = self.db.query(
            f"""
            SELECT PROJECT, JOB, ENV, WAREHOUSE_NAME, WAREHOUSE_SIZE,
                   EXECUTION_SECONDS, BYTES_SCANNED
            FROM (
                SELECT *
                FROM {self.cfg.table("ADVISOR_JOB_RUNS")}
                WHERE FINISHED_AT > DATEADD('day', -%(days)s, CURRENT_TIMESTAMP())
                  AND FAILED_QUERIES = 0
                  AND EXECUTION_SECONDS > 0
                ORDER BY FINISHED_AT DESC
                LIMIT {MAX_RUNS}
            )
            ORDER BY FINISHED_AT
            """,
            {"days": HISTORY_DAYS},
        )
        return to_observations(rows)

    def refresh_footprint(self) -> None:
        """Replace the footprint snapshot with the current state of the view."""
        self.db.execute(
            f"""
            INSERT OVERWRITE INTO {self.cfg.table("ADVISOR_FOOTPRINT")}
                (PROJECT, JOB, ENV, OBJECT_DOMAIN, OBJECT_NAME, DIRECTION,
                 QUERIES, FIRST_SEEN, LAST_SEEN)
            SELECT PROJECT, JOB, ENV, OBJECT_DOMAIN, OBJECT_NAME, DIRECTION,
                   QUERIES, FIRST_SEEN, LAST_SEEN
            FROM {self.cfg.table("ADVISOR_PROJECT_FOOTPRINT")}
            """
        )

    # -- writing conclusions -----------------------------------------------

    def start_pass(self) -> str:
        pass_id = f"P-{uuid.uuid4().hex[:12]}"
        self.db.execute(
            f"INSERT INTO {self.cfg.table('ADVISOR_PASSES')} (PASS_ID, STATUS) "
            "VALUES (%(id)s, 'RUNNING')",
            {"id": pass_id},
        )
        return pass_id

    def finish_pass(self, pass_id: str, status: str, summary: dict[str, Any]) -> None:
        self.db.execute(
            f"""
            UPDATE {self.cfg.table("ADVISOR_PASSES")}
            SET FINISHED_AT = SYSDATE(), STATUS = %(status)s,
                RUNS_USED = %(runs)s, JOBS_SEEN = %(jobs)s,
                RECOMMENDATIONS = %(recs)s, CHANGES = %(changes)s,
                EXPERIMENTS = %(experiments)s, NOISE_SIGMA = %(sigma)s,
                TIME_VALUE_CREDITS_PER_HOUR = %(time_value)s, MAX_SIZE = %(max_size)s,
                ERROR = %(error)s
            WHERE PASS_ID = %(id)s
            """,
            {
                "id": pass_id,
                "status": status,
                "runs": summary.get("runs_used", 0),
                "jobs": summary.get("jobs_seen", 0),
                "recs": summary.get("recommendations", 0),
                "changes": summary.get("changes", 0),
                "experiments": summary.get("experiments", 0),
                "sigma": summary.get("noise_sigma"),
                # What this pass actually ran with. Readers of the
                # recommendations take the trade-off from here, not from config.
                "time_value": self.cfg.time_value,
                "max_size": self.cfg.max_size,
                "error": summary.get("error"),
            },
        )

    def write_recommendations(
        self, pass_id: str, items: list[tuple[JobKey, Recommendation]]
    ) -> None:
        rows = []
        for (project, job, env, warehouse), rec in items:
            by_size = {e.size: e for e in rec.estimates}
            now, to = by_size[rec.current_size], by_size[rec.recommended_size]
            rows.append(
                {
                    "pass_id": pass_id, "project": project, "job": job, "env": env,
                    "warehouse": warehouse, "kind": rec.kind,
                    "current_size": rec.current_size,
                    "recommended_size": rec.recommended_size,
                    "explore_size": rec.explore_size,
                    "saving": rec.saving_fraction,
                    "current_seconds": now.seconds, "recommended_seconds": to.seconds,
                    "current_credits": now.credits, "recommended_credits": to.credits,
                    "runs": rec.runs, "rationale": rec.rationale[:2000],
                    "estimates": json.dumps(
                        [
                            {
                                "size": e.size,
                                "seconds": round(e.seconds, 2),
                                "credits": round(e.credits, 6),
                                "objective": round(e.objective, 6),
                                "uncertainty": round(e.width, 4),
                            }
                            for e in rec.estimates
                        ]
                    ),
                }
            )
        sql = f"""
            INSERT INTO {self.cfg.table("ADVISOR_RECOMMENDATIONS")}
                (PASS_ID, PROJECT, JOB, ENV, WAREHOUSE_NAME, KIND, CURRENT_SIZE,
                 RECOMMENDED_SIZE, EXPLORE_SIZE, SAVING_FRACTION, CURRENT_SECONDS,
                 RECOMMENDED_SECONDS, CURRENT_CREDITS, RECOMMENDED_CREDITS,
                 RUNS_OBSERVED, RATIONALE, ESTIMATES)
            VALUES (%(pass_id)s, %(project)s, %(job)s, %(env)s, %(warehouse)s, %(kind)s,
                    %(current_size)s, %(recommended_size)s, %(explore_size)s, %(saving)s,
                    %(current_seconds)s, %(recommended_seconds)s, %(current_credits)s,
                    %(recommended_credits)s, %(runs)s, %(rationale)s, %(estimates)s)
        """
        for start in range(0, len(rows), 500):
            self.db.executemany(sql, rows[start : start + 500])


def to_observations(rows: list[dict[str, Any]]) -> tuple[list[Observation], dict[str, JobKey]]:
    """Turn ADVISOR_JOB_RUNS rows into observations, skipping what cannot be used.

    A warehouse size the advisor does not model (a Snowpark-optimised or
    otherwise non-standard one) is skipped rather than guessed at.
    """
    observations: list[Observation] = []
    identity: dict[str, JobKey] = {}
    skipped = 0
    for row in rows:
        size = size_index(row.get("WAREHOUSE_SIZE"))
        try:
            seconds = float(row.get("EXECUTION_SECONDS") or 0)
            gb = float(row.get("BYTES_SCANNED") or 0) / 1024**3
        except (TypeError, ValueError):
            skipped += 1
            continue
        fields: JobKey = (
            str(row.get("PROJECT") or ""), str(row.get("JOB") or ""),
            str(row.get("ENV") or ""), str(row.get("WAREHOUSE_NAME") or ""),
        )
        # Unit separator: cannot occur in an identifier, so the key is unambiguous.
        key = "\x1f".join(fields)
        observation = Observation(key, size if size is not None else -1, seconds, gb)
        if not observation.usable or not fields[0] or not fields[1]:
            skipped += 1
            continue
        identity[key] = fields
        observations.append(observation)
    if skipped:
        log.info("skipped %d run(s) that could not be used for learning", skipped)
    return observations, identity
