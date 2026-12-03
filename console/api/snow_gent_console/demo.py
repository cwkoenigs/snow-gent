"""The console against made-up data, for looking at it without an account.

    snow-gent-console --demo        (or: make console-demo)

Everything served here is synthetic, and says so: the masthead reads
DEMO.SYNTHETIC. It exists because three of the four pages show nothing until an
agent has run for days, a person has given verdicts, and jobs have been tagged —
and "deploy it for a week to see what the screen looks like" is not a way to
review a UI.

The advisor rows are not hand-written. They come from running the real sizing
model over the simulated fleet in `snow_advisor.simulator`, so the
recommendations, estimates and uncertainties on screen are what the learner
actually produces.

This module is the one place the console imports the advisor's code, and only
for that reason. The served app never does: it knows the advisor by its tables
alone. `tests/test_boundaries.py` allows exactly this exception.
"""

from __future__ import annotations

import json
import os
import random
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import FastAPI
from snow_advisor.simulator import make_fleet
from snow_advisor.sizing import SizingModel
from snow_gent.config import Config

from .app import create_app
from .conn import ReadOnlyDb


def _now() -> datetime:
    # State tables are TIMESTAMP_NTZ in UTC, so the fake returns naive UTC too.
    return datetime.now(UTC).replace(tzinfo=None, microsecond=0)


def _runs(rng: random.Random) -> list[dict]:
    now, rows = _now(), []
    for i in range(7 * 24 * 12):
        started = now - timedelta(minutes=5 * i + 1)
        failed = 700 < i < 704
        seconds = rng.uniform(25, 80) + (140 if 300 < i < 320 else 0)
        groups = max(0, int(rng.gauss(6, 3))) + (14 if 300 < i < 320 else 0)
        rows.append(
            {
                "RUN_ID": f"R-{i:012x}",
                "STARTED_AT": started,
                "FINISHED_AT": started + timedelta(seconds=seconds),
                "STATUS": "FAILED" if failed else "OK",
                "DURATION_MS": int(seconds * 1000),
                "GROUPS_CONSIDERED": 0 if failed else groups,
                "ALERTS_SENT": 1 if (i % 97 == 5 or 300 < i < 304) else 0,
                "ITERATIONS": groups * 3,
                "MODEL": "claude-4-sonnet",
                "ERROR": "OperationalError: 250001: could not connect to Snowflake backend"
                if failed else None,
            }
        )
    # The cycle in flight, as the real table always has one.
    rows[0].update(STATUS="RUNNING", FINISHED_AT=None, DURATION_MS=None,
                   GROUPS_CONSIDERED=None, ALERTS_SENT=None, ITERATIONS=None)
    return list(reversed(rows))


_EPISODES = [
    ("E-7f3a91c20b11", 0.4, "CRITICAL", "ALERTED", "task_history",
     "LOAD_ORDERS failed and auto-suspended; three downstream tasks are blocked",
     "ANALYTICS.CORE.LOAD_ORDERS failed three times in a row and hit "
     "SUSPEND_TASK_AFTER_NUM_FAILURES. It will not run again until resumed. "
     "BUILD_ORDER_FACTS, REFRESH_REVENUE_DASH and EXPORT_FINANCE depend on it.",
     "The source stage RAW.ORDERS_STAGE returned 'Insufficient privileges' from 02:10; "
     "a role grant was revoked at 02:04.", 0.91, 3, 2),
    ("E-2c81d4e7a903", 1.6, "HIGH", "ALERTED", "query_history",
     "Insufficient privileges on FINANCE.LEDGER for role REPORTING_SVC",
     "42 statements from REPORTING_SVC failed with error 3001 in fifteen minutes. "
     "Every scheduled finance report reads this table.",
     "SELECT on FINANCE.LEDGER is no longer granted to REPORTING_SVC.", 0.84, 42, 1),
    ("E-9b05c3f1d7e2", 3.2, "HIGH", "ALERTED", "event_table",
     "INGEST_API returning 5xx: connection pool exhausted",
     "The ingest service logged 318 'connection pool exhausted' errors. Request "
     "latency rose from 80ms to over 9s before requests began failing.",
     "Pool size is 10 and a long-running export has held 9 connections since 09:40.",
     0.62, 318, 0),
    ("E-51e0aa9d3c44", 5.0, "MEDIUM", "WATCHED", "query_history",
     "Statement timeout on DAILY_ATTRIBUTION, first occurrence",
     "One run of the attribution model was cancelled at STATEMENT_TIMEOUT_IN_SECONDS. "
     "It has not failed in earlier windows.",
     "Input volume is about 2.4x the trailing average today.", 0.7, 1, 1),
    ("E-0d4471b8e6f5", 7.5, "LOW", "WATCHED", "query_history",
     "Warehouse ETL_WH suspended mid-statement, auto-resumed",
     "Four statements failed as ETL_WH suspended and were retried successfully.",
     "Auto-suspend fired between two steps of the same job.", 0.88, 4, 1),
    ("E-c6f2390a17bd", 11.0, "MEDIUM", "WATCHED", "event_table",
     "FEATURE_STORE_SYNC: schema drift on column customer_segment",
     "The sync job logged a type mismatch for one column and skipped 1,204 rows.",
     "Upstream changed the column from NUMBER to VARCHAR.", 0.55, 12, 0),
    ("E-aa17e5c0942f", 20.0, "HIGH", "ALERTED", "task_history",
     "REFRESH_EXEC_DASHBOARD failed: object does not exist",
     "The 06:00 refresh failed because view MARTS.EXEC_SUMMARY_V was missing.",
     "The view was dropped by a deployment at 05:48 and recreated at 06:12.", 0.8, 1, 1),
    ("E-3e9d07f6b1a8", 30.0, "LOW", "WATCHED", "event_table",
     "Untriaged: JSONDecodeError in notebook kernel",
     "The agent could not complete triage (reached the iteration limit without "
     "reaching a conclusion). 2 occurrence(s) recorded from event_table for review.",
     "unknown", 0.0, 2, 0),
]


def _episodes() -> list[dict]:
    now = _now()
    return [
        {
            "EPISODE_ID": eid, "CREATED_AT": now - timedelta(hours=hours_ago),
            "FINGERPRINT": f"{abs(hash(eid)) % 16**16:016x}", "SOURCE": source,
            "SEVERITY": severity, "ACTION": action, "TITLE": title, "SUMMARY": summary,
            "LIKELY_CAUSE": cause, "CONFIDENCE": confidence, "OCCURRENCES": occurrences,
            "LESSONS_APPLIED": lessons, "DEGRADED": title.startswith("Untriaged"),
            "VERDICT": None, "VERDICT_NOTE": None, "REVIEWED_BY": None, "REVIEWED_AT": None,
        }
        for eid, hours_ago, severity, action, source, title, summary, cause,
            confidence, occurrences, lessons in _EPISODES
    ]


def _lessons() -> list[dict]:
    now = _now()
    rows = [
        ("seed-auth-failure", "ESCALATE",
         "Authentication or authorization failure, revoked grant, or insufficient privileges",
         "Escalate to HIGH on first occurrence. Include the role and object name in the alert.",
         "Access failures are rarely self-healing and often block a whole pipeline.",
         "seed", 0.81, 61, 9, 1, True),
        ("seed-task-failure-chain", "ESCALATE",
         "A scheduled task failed and has downstream dependent tasks",
         "Escalate to HIGH and name the dependent tasks, since the blast radius is larger "
         "than the failing task.",
         "The failing task is rarely the thing the on-call cares about; the blocked chain is.",
         "seed", 0.78, 34, 6, 1, True),
        ("L-4b1e77a09c21", "CONTEXT",
         "Statement timeouts on attribution or forecasting models on the first business "
         "day of a month",
         "Expect one. Input volume roughly doubles at month start; escalate only on a "
         "second consecutive failure.",
         "Three reviewed episodes: each first failure cleared on the scheduled retry.",
         "reflection", 0.66, 12, 3, 1, True),
        ("seed-warehouse-suspend", "SUPPRESS",
         "Query failed because the warehouse was suspended or resumed mid-statement",
         "Treat as LOW unless it recurs more than 5 times in the window.",
         "Transient by construction; alerting on it trains reviewers to ignore the channel.",
         "seed", 0.64, 88, 4, 2, True),
        ("L-90c3d2e1f7a6", "RUNBOOK",
         "Ingest service reporting connection pool exhaustion",
         "Check for a long-running export holding connections before restarting the service.",
         "Two incidents traced to the nightly export overlapping the morning load.",
         "agent", 0.52, 5, 0, 0, True),
        ("seed-deploy-window-noise", "SUPPRESS",
         "Burst of errors from a single service immediately following a deployment",
         "Prefer WATCHED over ALERTED for the first 10 minutes after a burst starts, "
         "unless severity is CRITICAL.",
         "Deploy-adjacent bursts usually self-resolve.",
         "seed", 0.21, 40, 1, 4, True),
        ("L-1f6a0b9d3e58", "SUPPRESS",
         "Any error from the DEV_SANDBOX database",
         "Treat as NOISE.",
         "Sandbox failures were assumed never to matter.",
         "reflection", 0.14, 22, 0, 5, False),
    ]
    return [
        {
            "LESSON_ID": lid, "KIND": kind, "PATTERN": pattern, "LESSON": lesson,
            "RATIONALE": why, "SOURCE": source, "EFFECTIVE_CONFIDENCE": conf,
            "HIT_COUNT": hits, "WIN_COUNT": wins, "LOSS_COUNT": losses, "ACTIVE": active,
            "CREATED_AT": now - timedelta(days=30), "UPDATED_AT": now - timedelta(days=i * 2 + 1),
        }
        for i, (lid, kind, pattern, lesson, why, source, conf, hits, wins, losses, active)
        in enumerate(rows)
    ]


_PROJECTS = ("churn-model", "revenue-forecast", "feature-store", "finance-reporting",
             "marketing-attribution", "customer-360", "experimentation")
_JOBS = ("train", "score", "backfill", "features", "export", "validate")
_WAREHOUSES = ("ML_WH", "ETL_WH", "REPORTING_WH")


def _advisor(rng: random.Random) -> tuple[list[dict], list[dict], dict]:
    """Recommendations from the real model over a simulated fleet."""
    fleet = make_fleet(28, rng, max_size=5)
    log, identity = [], {}
    for index, job in enumerate(fleet):
        identity[job.key] = (
            _PROJECTS[index % len(_PROJECTS)],
            f"{_JOBS[index % len(_JOBS)]}-{index // len(_JOBS) + 1}",
            "prod",
            _WAREHOUSES[index % len(_WAREHOUSES)],
        )
        # A third of jobs have only ever run at one size (so: trial runs); the
        # rest have a little history either side.
        sizes = [job.start_size] if index % 3 == 0 else [
            job.start_size, max(job.start_size - 1, 0), min(job.start_size + 1, 5)
        ]
        for run in range(24):
            log.append(job.run(sizes[run % len(sizes)], rng))
        log.append(job.run(job.start_size, rng))   # the size it runs on today

    model = SizingModel(1.0)
    model.fit(log)
    now, recs = _now(), []
    for job in fleet:
        rec = model.recommend(job.key, max_size=5)
        if rec is None:
            continue
        project, name, env, warehouse = identity[job.key]
        by_size = {e.size: e for e in rec.estimates}
        current, target = by_size[rec.current_size], by_size[rec.recommended_size]
        recs.append(
            {
                "PROJECT": project, "JOB": name, "ENV": env, "WAREHOUSE_NAME": warehouse,
                "KIND": rec.kind, "CURRENT_SIZE": rec.current_size,
                "RECOMMENDED_SIZE": rec.recommended_size, "EXPLORE_SIZE": rec.explore_size,
                "SAVING_FRACTION": rec.saving_fraction,
                "CURRENT_SECONDS": current.seconds, "RECOMMENDED_SECONDS": target.seconds,
                "CURRENT_CREDITS": current.credits, "RECOMMENDED_CREDITS": target.credits,
                "RUNS_OBSERVED": rec.runs, "RATIONALE": rec.rationale,
                "ESTIMATES": json.dumps(
                    [{"size": e.size, "seconds": e.seconds, "credits": e.credits,
                      "objective": e.objective, "uncertainty": e.width} for e in rec.estimates]
                ),
                "CREATED_AT": now - timedelta(hours=5),
            }
        )
    recs.sort(key=lambda r: (r["KIND"] != "CHANGE", r["EXPLORE_SIZE"] is None,
                             -r["SAVING_FRACTION"]))

    projects = []
    for project in _PROJECTS:
        mine = [key for key, ident in identity.items() if ident[0] == project]
        seconds = sum(o.seconds for o in log if o.key in mine)
        projects.append(
            {
                "PROJECT": project, "JOBS": len(mine),
                "WAREHOUSES": len({identity[k][3] for k in mine}),
                "RUNS": sum(1 for o in log if o.key in mine),
                "EXECUTION_SECONDS": seconds,
                "GB_SCANNED": sum(o.gb_scanned for o in log if o.key in mine),
                "RUNS_WITH_FAILURES": rng.randint(0, 3),
                "LAST_RUN_AT": now - timedelta(hours=rng.uniform(1, 20)),
            }
        )
    projects.sort(key=lambda p: -p["EXECUTION_SECONDS"])

    last_pass = {
        "PASS_ID": "P-demo00000001", "STARTED_AT": now - timedelta(hours=5),
        "FINISHED_AT": now - timedelta(hours=5) + timedelta(seconds=41), "STATUS": "OK",
        "RUNS_USED": len(log), "JOBS_SEEN": len(fleet), "RECOMMENDATIONS": len(recs),
        "CHANGES": sum(r["KIND"] == "CHANGE" for r in recs),
        "EXPERIMENTS": sum(r["EXPLORE_SIZE"] is not None for r in recs),
        "NOISE_SIGMA": model.noise.sigma, "TIME_VALUE_CREDITS_PER_HOUR": 1.0,
        "MAX_SIZE": "2X-Large", "ERROR": None,
    }
    return recs, projects, last_pass


def _footprint(project: str) -> list[dict]:
    now = _now()
    slug = project.upper().replace("-", "_")
    rows = [
        ("Table", f"RAW.{slug}.EVENTS", "READ", "features-1", 412),
        ("Table", "RAW.CRM.CUSTOMERS", "READ", "features-1", 96),
        ("Table", f"ANALYTICS.{slug}.FEATURES", "WRITE", "features-1", 48),
        ("Table", f"ANALYTICS.{slug}.FEATURES", "READ", "train-1", 51),
        ("Stage", f"ML.{slug}.MODEL_STAGE", "WRITE", "train-1", 24),
        ("Stage", f"ML.{slug}.MODEL_STAGE", "READ", "score-1", 168),
        ("Table", f"ANALYTICS.{slug}.SCORES", "WRITE", "score-1", 168),
        ("View", "MARTS.REPORTING.CUSTOMER_SUMMARY_V", "READ", "export-1", 30),
        ("Warehouse", "ML_WH", "USE", "train-1", 75),
        ("Warehouse", "ETL_WH", "USE", "features-1", 556),
    ]
    return [
        {"JOB": job, "ENV": "prod", "OBJECT_DOMAIN": domain, "OBJECT_NAME": name,
         "DIRECTION": direction, "QUERIES": queries,
         "FIRST_SEEN": now - timedelta(days=29), "LAST_SEEN": now - timedelta(hours=3 + i)}
        for i, (domain, name, direction, job, queries) in enumerate(rows)
    ]


class DemoDb(ReadOnlyDb):
    """Answers each of the console's statements from memory.

    Verdicts given in the demo are kept for the life of the process, so the
    review flow can be tried end to end.
    """

    def __init__(self) -> None:
        rng = random.Random(20261201)
        self._runs = _runs(rng)
        self._episodes = _episodes()
        self._lessons = _lessons()
        self._recs, self._projects, self._last_pass = _advisor(rng)
        # One already-reviewed episode, so "Reviewed" is not empty on arrival.
        self._episodes[6].update(
            VERDICT="NOISE", VERDICT_NOTE="view is recreated by every deploy; brief gap expected",
            REVIEWED_BY="DEMO_REVIEWER", REVIEWED_AT=_now() - timedelta(hours=18),
        )

    def close(self) -> None:
        pass

    def _run(self, sql: str, params: dict[str, Any] | None, *, fetch: bool) -> Any:
        params = params or {}
        if not fetch:
            return self._record(params)

        since = _now() + timedelta(hours=int(params.get("back", -24)))
        in_window = [r for r in self._runs if r["STARTED_AT"] > since]

        if "AS EPISODES" in sql:
            match = [e for e in self._episodes if e["EPISODE_ID"] == params["id"]]
            return [{"EPISODES": len(match), "VERDICTS": sum(bool(e["VERDICT"]) for e in match)}]
        if "ADVISOR_PASSES" in sql:
            return [self._last_pass]
        if "ADVISOR_LATEST_RECOMMENDATIONS" in sql:
            return self._recs
        if "ADVISOR_FOOTPRINT" in sql:
            return _footprint(params["project"])
        if "ADVISOR_JOB_RUNS" in sql:
            return self._projects
        if "LESSONS_SCORED" in sql:
            return self._lessons
        if "PENDING_VERDICTS" in sql:
            given = sum(bool(e["VERDICT"]) for e in self._episodes)
            return [{"PENDING_VERDICTS": max(given - 1, 0), "TOTAL_VERDICTS": given + 37,
                     "LAST_REFLECTED_AT": _now() - timedelta(hours=9)}]
        if "LESSONS_APPLIED" in sql:
            return self._filtered_episodes(sql, since)
        if "ALERTS_DELIVERED" in sql:
            return [{"ALERTS_DELIVERED": 0, "ALERTS_UNDELIVERED": 0,
                     "ALERTS_DRY_RUN": sum(r["ALERTS_SENT"] or 0 for r in in_window)}]
        if "TOTAL_RUNS" in sql:
            done = [r for r in in_window if r["DURATION_MS"] is not None]
            return [{
                "TOTAL_RUNS": len(in_window),
                "FAILED_RUNS": sum(r["STATUS"] == "FAILED" for r in in_window),
                "ALERTS_SENT": sum(r["ALERTS_SENT"] or 0 for r in in_window),
                "GROUPS_CONSIDERED": sum(r["GROUPS_CONSIDERED"] or 0 for r in in_window),
                "LAST_RUN_AT": in_window[-1]["STARTED_AT"] if in_window else None,
                "AVG_DURATION_MS": (
                    sum(r["DURATION_MS"] for r in done) / len(done) if done else None
                ),
                "MAX_DURATION_MS": max((r["DURATION_MS"] for r in done), default=None),
            }]
        if "AS N" in sql:
            counts: dict[tuple[str, str], int] = {}
            for episode in self._episodes:
                if episode["CREATED_AT"] > since:
                    key = (episode["SEVERITY"], episode["ACTION"])
                    counts[key] = counts.get(key, 0) + 1
            extra = max(len(in_window) // 12, 1)
            counts[("NOISE", "SUPPRESSED")] = extra * 3
            counts[("LOW", "WATCHED")] = counts.get(("LOW", "WATCHED"), 0) + extra
            return [{"SEVERITY": s, "ACTION": a, "N": n} for (s, a), n in counts.items()]
        if "RECIPIENTS" in sql:
            return [
                {"ALERT_ID": f"A-{e['EPISODE_ID'][2:]}", "EPISODE_ID": e["EPISODE_ID"],
                 "FINGERPRINT": e["FINGERPRINT"], "SEVERITY": e["SEVERITY"],
                 "SUBJECT": f"[snow-gent][{e['SEVERITY']}] {e['TITLE']}",
                 "RECIPIENTS": "oncall@example.com", "STATUS": "DRY_RUN", "ERROR": None,
                 "SENT_AT": e["CREATED_AT"]}
                for e in self._episodes
                if e["ACTION"] == "ALERTED" and e["CREATED_AT"] > since
            ]
        if "SUPPRESS_UNTIL" in sql:
            now = _now()
            return [
                {"FINGERPRINT": "a41c09e2b7d35f18", "REASON": "agent: warehouse auto-suspend "
                 "between job steps", "SUPPRESS_UNTIL": now + timedelta(days=4),
                 "CREATED_BY": "SNOW_GENT_SVC", "CREATED_AT": now - timedelta(days=3),
                 "IS_INDEFINITE": False},
                {"FINGERPRINT": "0be7d6641fa2c903", "REASON": "legacy dev job, decommission "
                 "scheduled Q1", "SUPPRESS_UNTIL": None, "CREATED_BY": "PLATFORM_ADMIN",
                 "CREATED_AT": now - timedelta(days=40), "IS_INDEFINITE": True},
            ]
        if "STATUS = 'FAILED'" in sql:
            return [r for r in reversed(in_window) if r["STATUS"] == "FAILED"][:20]
        if "DURATION_MS" in sql:
            return in_window
        return []

    def _filtered_episodes(self, sql: str, since: datetime) -> list[dict]:
        rows = [e for e in self._episodes if e["CREATED_AT"] > since]
        if "f.VERDICT IS NULL AND e.ACTION = 'ALERTED'" in sql:
            return [e for e in rows if not e["VERDICT"] and e["ACTION"] == "ALERTED"]
        if "AND f.VERDICT IS NOT NULL" in sql:
            return [e for e in rows if e["VERDICT"]]
        for action in ("ALERTED", "WATCHED", "SUPPRESSED"):
            if f"AND e.ACTION = '{action}'" in sql:
                return [e for e in rows if e["ACTION"] == action]
        return rows

    def _record(self, params: dict[str, Any]) -> int:
        for episode in self._episodes:
            if episode["EPISODE_ID"] == params["eid"] and not episode["VERDICT"]:
                episode.update(
                    VERDICT=params["verdict"], VERDICT_NOTE=params["note"] or None,
                    REVIEWED_BY=params["by"] or "DEMO_REVIEWER", REVIEWED_AT=_now(),
                )
                return 1
        return 0


def build() -> FastAPI:
    """Entry point for `uvicorn snow_gent_console.demo:build --factory`."""
    for key in list(os.environ):
        if key.startswith("SNOW_GENT_") and key != "SNOW_GENT_CONSOLE_WEB_DIST":
            del os.environ[key]
    os.environ.update(
        SNOW_GENT_DATABASE="DEMO", SNOW_GENT_SCHEMA="SYNTHETIC",
        SNOW_GENT_WAREHOUSE="NO_CONNECTION", SNOW_GENT_EVENT_TABLE="DEMO.SYNTHETIC.EVENTS",
        SNOW_GENT_DRY_RUN="true",
    )
    return create_app(Config.from_env(), DemoDb())

