"""FastAPI app serving the console.

One composite endpoint (`/api/dashboard`) rather than a route per panel. The
dashboard polls, and every panel is scoped by the same time window — fetching
them separately would let the KPI row and the charts disagree by one cycle
whenever a poll straddles a run boundary. One query set, one snapshot, numbers
that always agree.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from snow_gent.config import Config, ConfigError

from . import queries
from .conn import VALID_VERDICTS, QueryBusyError, ReadOnlyDb, VerdictWriter

log = logging.getLogger(__name__)

# The built frontend, when there is one. In development Vite serves the app on
# its own port and proxies /api here, so this simply will not exist.
#
# The relative path only holds when running from a source checkout. In the
# container the package lives in site-packages, where walking up from __file__
# lands nowhere near the bundle — so the image states the path outright.
WEB_DIST = Path(
    os.environ.get("SNOW_GENT_CONSOLE_WEB_DIST")
    or Path(__file__).resolve().parents[2] / "web" / "dist"
)

# How long a dashboard snapshot stays fresh. Polling browsers (and a second tab)
# should not each wake the warehouse; five seconds is well under the poll
# interval and far under the agent's own cycle time, so nothing looks stale.
CACHE_TTL_SECONDS = 5.0

VALID_WINDOWS = (1, 6, 24, 72, 168)

# Where the advisor's tables are. The advisor is a separate piece with its own
# schema and its own config file; this is the one thing the console is told
# about it. Unset, it is assumed to sit beside the agent's schema under the
# advisor's default name.
ADVISOR_FQN_ENV = "SNOW_GENT_CONSOLE_ADVISOR_FQN"
_FQN = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*\.[A-Za-z_][A-Za-z0-9_$]*$")


def _advisor_fqn(cfg: Config) -> str:
    fqn = os.environ.get(ADVISOR_FQN_ENV, "").strip() or f"{cfg.database}.ADVISOR"
    if not _FQN.match(fqn):
        # It is substituted into SQL as an identifier, so it has to be one.
        raise ConfigError(
            f"{ADVISOR_FQN_ENV} must be DATABASE.SCHEMA with plain identifiers, got {fqn!r}"
        )
    return fqn


# Snowflake's ingress sets this on every request to a public SPCS endpoint,
# after it has authenticated the caller. It is how a verdict gets attributed to
# the person who gave it rather than to the service's own user. Absent when
# running locally, where the connection's user is recorded instead.
CALLER_HEADER = "Sf-Context-Current-User"


class VerdictIn(BaseModel):
    verdict: str = Field(max_length=32)
    note: str = Field(default="", max_length=4000)


def _snap(hours: int) -> int:
    """Nearest supported window, so every client shares the same buckets."""
    return hours if hours in VALID_WINDOWS else min(VALID_WINDOWS, key=lambda w: abs(w - hours))


def _encode(payload: Any) -> Any:
    return json.loads(json.dumps(payload, default=_json_default))


def _guarded(read: Any) -> Any:
    """Run a read, turning its failures into the two statuses the UI expects."""
    try:
        return read()
    except QueryBusyError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - the browser needs the reason
        log.exception("console query failed")
        raise HTTPException(
            status_code=502,
            detail=f"Snowflake query failed: {type(exc).__name__}: {exc}",
        ) from exc


def _parse_estimates(row: dict) -> dict:
    """ESTIMATES is a VARIANT, which the connector hands back as JSON text."""
    raw = row.get("estimates")
    if isinstance(raw, str):
        try:
            row["estimates"] = json.loads(raw)
        except ValueError:
            row["estimates"] = []
    elif raw is None:
        row["estimates"] = []
    return row


class _Snapshot:
    """Tiny TTL cache keyed by window size."""

    def __init__(self, ttl: float) -> None:
        self._ttl = ttl
        self._lock = threading.Lock()
        self._entries: dict[int, tuple[float, dict]] = {}

    def get(self, hours: int) -> dict | None:
        with self._lock:
            entry = self._entries.get(hours)
            if entry and (time.monotonic() - entry[0]) < self._ttl:
                return entry[1]
            return None

    def put(self, hours: int, payload: dict) -> None:
        with self._lock:
            self._entries[hours] = (time.monotonic(), payload)


def _json_default(value: Any) -> Any:
    """Serialise what json cannot handle natively.

    Decimal has to become a float rather than falling through to str. The
    connector returns every AVG and SUM over a NUMBER column as Decimal, and
    stringifying those ships `"94608.500000"` to a browser that is expecting a
    number — which renders as an em-dash where a duration belongs. Numbers must
    arrive as numbers; only genuinely opaque values get str().
    """
    if isinstance(value, Decimal):
        return float(value)
    return str(value)


def _lower(rows: list[dict]) -> list[dict]:
    """Snowflake returns SCREAMING_CASE keys; the frontend speaks snake_case."""
    return [{k.lower(): v for k, v in row.items()} for row in rows]


def _lower_one(row: dict) -> dict:
    return {k.lower(): v for k, v in row.items()}


def _probe_agent_status(url: str, timeout: float = 2.0) -> dict | None:
    """Ask the running agent's own health server how it thinks it is doing.

    Optional. The dashboard derives everything it strictly needs from
    AGENT_RUNS; this just adds process-level facts (uptime, consecutive
    failures as the process counts them) that the tables cannot know. A slow or
    dead agent must not stall the dashboard, hence the short timeout and the
    swallowed error.
    """
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310 - operator-supplied
            return json.loads(resp.read().decode())
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        log.debug("agent status probe failed for %s", url, exc_info=True)
        return None


def _derive_health(runs: list[dict], poll_interval_seconds: int) -> dict:
    """Work out service health from run history alone.

    Deliberately independent of the agent's /status probe: the console is most
    useful precisely when the agent is unreachable, and a dashboard that can
    only report health while the thing it monitors is healthy is not a
    monitoring dashboard.
    """
    if not runs:
        return {
            "state": "unknown",
            "reason": "no runs recorded in this window",
            "consecutive_failures": 0,
            "seconds_since_last_run": None,
            "overruns": 0,
        }

    last = runs[-1]
    started = last.get("started_at")
    seconds_since = None
    if isinstance(started, datetime):
        # State tables are NTZ in UTC; compare against a UTC-naive now.
        seconds_since = (datetime.now(UTC).replace(tzinfo=None) - started).total_seconds()

    # The runner writes RUNNING when a cycle starts and only its own finish
    # clears it. So the newest RUNNING row is the cycle in flight — no verdict
    # yet — and any older one never finished: the process died mid-cycle.
    # Reading RUNNING as "not failed" let a failure streak show as healthy for
    # the length of every cycle, and hid a killed cycle completely.
    in_flight = last.get("status") == "RUNNING"
    settled = runs[:-1] if in_flight else runs
    abandoned = sum(1 for r in settled if r.get("status") == "RUNNING")

    consecutive = 0
    for run in reversed(settled):
        if run.get("status") in ("FAILED", "RUNNING"):
            consecutive += 1
        else:
            break

    # server.py warns when a cycle outlasts its interval — surface the same fact.
    budget_ms = poll_interval_seconds * 1000
    overruns = sum(1 for r in settled if (r.get("duration_ms") or 0) > budget_ms)
    if in_flight and seconds_since is not None and seconds_since > poll_interval_seconds:
        overruns += 1

    if consecutive >= 3:
        state, reason = "degraded", f"{consecutive} consecutive failed cycles"
    elif seconds_since is not None and seconds_since > poll_interval_seconds * 3:
        state, reason = "stalled", f"no cycle for {int(seconds_since)}s"
    elif consecutive:
        state, reason = "warning", f"{consecutive} failed cycle(s) since last success"
    elif abandoned:
        state, reason = "warning", f"{abandoned} cycle(s) started but never finished"
    elif overruns:
        state, reason = "warning", f"{overruns} cycle(s) ran longer than the poll interval"
    elif not settled:
        # Same rule as the empty window: nothing has completed, so there is
        # nothing to call healthy yet.
        state, reason = "unknown", "no completed cycles in this window"
    else:
        state, reason = "ok", "cycles completing within budget"

    return {
        "state": state,
        "reason": reason,
        "consecutive_failures": consecutive,
        "seconds_since_last_run": seconds_since,
        "overruns": overruns,
    }


def _public_config(cfg: Config) -> dict:
    """Non-secret settings worth showing an operator.

    Recipients are reported as a count, not addresses — the console is a
    read-only viewer and has no reason to put a distribution list on screen.
    """
    return {
        "database": cfg.database,
        "schema": cfg.schema,
        "warehouse": cfg.warehouse,
        "sources": list(cfg.sources),
        "cortex_model": cfg.cortex_model,
        "poll_interval_seconds": cfg.poll_interval_seconds,
        "lookback_minutes": cfg.lookback_minutes,
        "min_severity_to_alert": cfg.min_severity_to_alert,
        "max_alerts_per_run": cfg.max_alerts_per_run,
        "max_groups_per_run": cfg.max_groups_per_run,
        "dedupe_window_minutes": cfg.dedupe_window_minutes,
        "dry_run": cfg.dry_run,
        "recipient_count": len(cfg.alert_recipients),
    }


def create_app(cfg: Config | None = None, db: ReadOnlyDb | None = None) -> FastAPI:
    """Build the app. `db` is injectable so the routes can be tested, and the
    UI demonstrated, without a Snowflake account."""
    cfg = cfg or Config.from_env()
    db = db or ReadOnlyDb(cfg)
    advisor_fqn = _advisor_fqn(cfg)
    verdicts = VerdictWriter(db, cfg)
    cache = _Snapshot(CACHE_TTL_SECONDS)
    agent_status_url = os.environ.get("SNOW_GENT_CONSOLE_AGENT_STATUS_URL", "")

    app = FastAPI(title="snow-gent console", version="0.1.0")

    # Vite's dev server runs on its own origin and proxies /api, but a developer
    # hitting the API directly from the browser should not be met with a CORS
    # wall. Localhost only — this app is never meant to face the internet.
    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=r"http://(localhost|127\.0\.0\.1):\d+",
        allow_methods=["GET", "POST"],
        allow_headers=["*"],
    )

    @app.get("/healthz")
    def healthz() -> dict:
        return {"status": "ok"}

    @app.get("/api/dashboard")
    def dashboard(hours: int = Query(24, ge=1, le=168)) -> JSONResponse:
        if hours not in VALID_WINDOWS:
            # Snap to the nearest supported preset so the cache stays small and
            # every client shares the same buckets.
            hours = min(VALID_WINDOWS, key=lambda w: abs(w - hours))

        cached = cache.get(hours)
        if cached is not None:
            return JSONResponse(cached)

        try:
            runs = _lower(queries.runs(db, cfg, hours))
            totals = _lower_one(queries.totals(db, cfg, hours) or {})
            totals.update(_lower_one(queries.alert_delivery(db, cfg, hours) or {}))
            mix = _lower(queries.episode_mix(db, cfg, hours))
            alerts = _lower(queries.recent_alerts(db, cfg, hours))
            failures = _lower(queries.failures(db, cfg, hours))
            suppressions = _lower(queries.active_suppressions(db, cfg))
        except QueryBusyError as exc:
            # Distinct from a query failure: the connection is wedged, not the
            # query wrong. 503 says "try again", and returning at all is the
            # point — the previous behaviour was to block until the threadpool
            # filled and the whole app stopped answering.
            log.warning("dashboard request gave up waiting for the connection")
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - the browser needs the reason
            log.exception("dashboard query failed")
            raise HTTPException(
                status_code=502,
                detail=f"Snowflake query failed: {type(exc).__name__}: {exc}",
            ) from exc

        payload = {
            "generated_at": datetime.now(UTC).isoformat(),
            "window_hours": hours,
            "config": _public_config(cfg),
            "health": _derive_health(runs, cfg.poll_interval_seconds),
            "agent_status": _probe_agent_status(agent_status_url) if agent_status_url else None,
            # Lets the UI tell "no probe set up" from "probe set up, agent not
            # answering" — both arrive as a null agent_status.
            "agent_status_configured": bool(agent_status_url),
            "totals": totals,
            "runs": runs,
            "episode_mix": mix,
            "alerts": alerts,
            "failures": failures,
            "suppressions": suppressions,
        }
        encoded = json.loads(json.dumps(payload, default=_json_default))
        cache.put(hours, encoded)
        return JSONResponse(encoded)

    # -- review ----------------------------------------------------------------

    @app.get("/api/episodes")
    def episodes(
        hours: int = Query(24, ge=1, le=168), show: str = Query("needs_review")
    ) -> JSONResponse:
        hours = _snap(hours)
        if show not in queries.EPISODE_FILTERS:
            show = "needs_review"
        rows = _guarded(lambda: _lower(queries.episodes(db, cfg, hours, show)))
        return JSONResponse(
            _encode({"window_hours": hours, "show": show, "episodes": rows})
        )

    @app.post("/api/episodes/{episode_id}/verdict")
    def give_verdict(episode_id: str, body: VerdictIn, request: Request) -> JSONResponse:
        """Record a human verdict. The console's only write — see conn.py."""
        verdict = body.verdict.strip().upper()
        if verdict not in VALID_VERDICTS:
            raise HTTPException(
                status_code=422, detail=f"verdict must be one of {list(VALID_VERDICTS)}"
            )
        if len(episode_id) > 64:
            raise HTTPException(status_code=404, detail="no such episode")

        caller = request.headers.get(CALLER_HEADER, "").strip()
        feedback_id = f"F-{uuid.uuid4().hex[:12]}"
        written = _guarded(
            lambda: verdicts.record(feedback_id, episode_id, verdict, body.note.strip(), caller)
        )
        if not written:
            # Nothing was inserted: work out which of the two reasons applies
            # so the reviewer is told something they can act on.
            state = _lower_one(_guarded(lambda: queries.episode_review_state(db, cfg, episode_id)))
            if not int(state.get("episodes") or 0):
                raise HTTPException(status_code=404, detail=f"no episode {episode_id}")
            raise HTTPException(
                status_code=409, detail="this episode already has a verdict"
            )
        log.info("verdict %s on %s by %s", verdict, episode_id, caller or "<connection user>")
        return JSONResponse({"feedback_id": feedback_id, "episode_id": episode_id,
                             "verdict": verdict}, status_code=201)

    # -- lessons ---------------------------------------------------------------

    @app.get("/api/lessons")
    def lessons() -> JSONResponse:
        def read() -> dict:
            return {
                "lessons": _lower(queries.lessons(db, cfg)),
                "backlog": _lower_one(queries.feedback_backlog(db, cfg) or {}),
                "min_lesson_confidence": cfg.min_lesson_confidence,
            }

        return JSONResponse(_encode(_guarded(read)))

    # -- advisor ---------------------------------------------------------------

    @app.get("/api/advisor")
    def advisor() -> JSONResponse:
        """Recommendations and the project list.

        The advisor is a separate piece and optional: its tables only exist
        once `make advisor-sql` has been run. A missing table is reported as
        "not set up" rather than as an error, because on a fresh deployment
        that is simply the truth.
        """
        try:
            last_pass = _lower_one(queries.advisor_last_pass(db, advisor_fqn) or {})
            payload = {
                "available": True,
                "last_pass": last_pass,
                "recommendations": [
                    _parse_estimates(row)
                    for row in _lower(queries.advisor_recommendations(db, advisor_fqn))
                ],
                "projects": _lower(queries.advisor_projects(db, advisor_fqn)),
                # Read from the pass, not from configuration: it is what that
                # pass actually ran with, and the console holds none of the
                # advisor's settings.
                "time_value_credits_per_hour": last_pass.get("time_value_credits_per_hour"),
                "max_size": last_pass.get("max_size"),
            }
        except QueryBusyError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except Exception as exc:  # noqa: BLE001
            log.info("advisor tables not readable: %s", exc)
            payload = {
                "available": False,
                "reason": f"{type(exc).__name__}: {exc}",
            }
        return JSONResponse(_encode(payload))

    @app.get("/api/advisor/footprint")
    def footprint(project: str = Query(..., min_length=1, max_length=200)) -> JSONResponse:
        rows = _guarded(lambda: _lower(queries.advisor_footprint(db, advisor_fqn, project)))
        return JSONResponse(_encode({"project": project, "objects": rows}))

    if WEB_DIST.is_dir():
        # html=True makes the SPA entry point the fallback for unknown paths.
        app.mount("/", StaticFiles(directory=str(WEB_DIST), html=True), name="web")
    else:
        @app.get("/")
        def index() -> dict[str, Any]:
            return {
                "service": "snow-gent console API",
                "note": "frontend not built; run `npm run dev` in console/web "
                "or `npm run build` to serve it from here",
                "endpoints": ["/api/dashboard?hours=24", "/healthz"],
            }

    return app


def build() -> FastAPI:
    """Entry point for `uvicorn snow_gent_console.app:build --factory`."""
    try:
        return create_app()
    except ConfigError as exc:
        raise SystemExit(
            f"configuration error: {exc}\n\n"
            "The console reads the same environment as the agent. "
            "Run `make render` at the repo root, or provide a .env."
        ) from exc
