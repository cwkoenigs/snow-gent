"""Cycle orchestration: collect -> triage -> enforce -> notify -> record.

This module is where the guardrails live. The agent proposes; the runner
disposes. Everything that could cause real-world harm — sending mail, writing
suppressions — happens here, after deterministic checks the model cannot talk
its way past.

Order of enforcement matters and is deliberate:
  1. Suppression list   (skip before spending a single token)
  2. Severity floor     (model wanted to page; policy says this tier does not)
  3. Dedupe window      (already paged on this signature recently)
  4. Per-run alert cap  (a platform-wide outage should page once, not 40 times)

Silencing is privileged too. Alerting spuriously is noisy and self-correcting;
muting a signature is quiet and self-reinforcing, because a suppressed
fingerprint short-circuits before inference and so can never be reconsidered.
A model that is wrong in the SUPPRESS direction blinds the monitor permanently
and nobody finds out. `_enforce` therefore gates SUPPRESS at least as hard as
ALERT: a high-severity, low-confidence, or previously-paged signature cannot be
muted on the model's say-so, and a model-authored mute is always time-boxed.
Indefinite suppression is reserved for humans.

Failure is contained per group. One signature whose triage or bookkeeping
raises is logged and skipped; the rest of the cycle carries on. Only a run of
consecutive failures — the signature of a dead connection rather than a bad
record — aborts the cycle.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from snow_core.db import Db

from .agent import TriageAgent
from .collect import SignalGroup, catch_up_window, collect, default_window
from .config import Config, severity_at_least
from .cortex import Cortex
from .memory import Memory, bounded_json
from .notify import Notifier, format_body
from .skills import SkillLibrary
from .tools import build_registry

log = logging.getLogger(__name__)

# This many groups failing back to back means the problem is the cycle, not the
# groups: a dropped connection fails every statement the same way. Stop and let
# the run be recorded as FAILED instead of logging the same traceback 25 times.
MAX_CONSECUTIVE_GROUP_FAILURES = 3


class Runner:
    def __init__(self, db: Db, cfg: Config) -> None:
        self.db = db
        self.cfg = cfg
        self.cortex = Cortex(db, cfg.cortex_model, cfg.embed_model)
        self.memory = Memory(db, cfg, self.cortex)
        self.skills = SkillLibrary.load(cfg.skills_dir)
        self.registry = build_registry(db, cfg, self.memory, self.skills)
        self.agent = TriageAgent(cfg, self.cortex, self.memory, self.registry, self.skills)
        self.notifier = Notifier(db, cfg)

    def run_once(self, now: datetime | None = None) -> dict[str, Any]:
        run_id = f"R-{uuid.uuid4().hex[:12]}"
        window_start, window_end = self._window(now)
        log.info(
            "run %s: window %s -> %s (model=%s, dry_run=%s)",
            run_id, window_start, window_end, self.cfg.cortex_model, self.cfg.dry_run,
        )
        self._start_run(run_id, window_start, window_end)

        summary = {
            "run_id": run_id,
            "window_start": window_start.isoformat(),
            "window_end": window_end.isoformat(),
            "groups_considered": 0,
            "groups_failed": 0,
            "groups_deferred": 0,
            "alerts_sent": 0,
            "suppressed": 0,
            "watched": 0,
            "iterations": 0,
            "episodes": [],
        }

        try:
            groups = collect(self.db, self.cfg, window_start, window_end)

            alerts_sent = 0
            triaged = 0
            consecutive_failures = 0
            group_errors: list[str] = []
            for position, group in enumerate(groups):
                # The cap bounds *inference*, so only groups that reach the
                # model spend it. Counting suppressed groups against it had a
                # perverse effect: groups are ranked by volume, muted
                # signatures are usually the loudest, and so the noise a human
                # had already silenced would fill every slot and starve the
                # new, quiet failure the agent exists to catch.
                if triaged >= self.cfg.max_groups_per_run:
                    summary["groups_deferred"] = len(groups) - position
                    log.warning(
                        "triage cap of %d reached; deferring %d group(s) to the next cycle",
                        self.cfg.max_groups_per_run, summary["groups_deferred"],
                    )
                    break

                summary["groups_considered"] += 1
                try:
                    result = self._handle_group(run_id, group, alerts_sent)
                except Exception as exc:  # noqa: BLE001 - one bad group must not blind the rest
                    log.exception("group %s failed; continuing with the rest", group.fingerprint)
                    triaged += 1  # it may well have spent inference before failing
                    consecutive_failures += 1
                    summary["groups_failed"] += 1
                    group_errors.append(f"{group.fingerprint}: {type(exc).__name__}: {exc}")
                    summary["episodes"].append(
                        {
                            "fingerprint": group.fingerprint,
                            "outcome": "FAILED",
                            "reason": f"{type(exc).__name__}: {exc}",
                            "iterations": 0,
                        }
                    )
                    if consecutive_failures >= MAX_CONSECUTIVE_GROUP_FAILURES:
                        raise RuntimeError(
                            f"{consecutive_failures} groups failed in a row; aborting the "
                            f"cycle. Last error: {type(exc).__name__}: {exc}"
                        ) from exc
                    continue

                consecutive_failures = 0
                summary["episodes"].append(result)
                summary["iterations"] += result.get("iterations", 0)
                if result.get("triaged", True):
                    triaged += 1
                if result["outcome"] == "ALERTED":
                    alerts_sent += 1
                    # Kept current inside the loop, not assigned after it: a
                    # cycle that raises partway must still report the pages it
                    # already sent, or the recorded count contradicts the inbox.
                    summary["alerts_sent"] = alerts_sent
                elif result["outcome"] == "SUPPRESSED":
                    summary["suppressed"] += 1
                else:
                    summary["watched"] += 1

            # A cycle with isolated group failures still read its window and
            # acted on everything else, so it is OK — with the failures on the
            # record rather than hidden behind the status.
            note = None
            if group_errors:
                note = f"{len(group_errors)} group(s) failed: " + "; ".join(group_errors)[:2000]
                summary["group_errors"] = group_errors
            self._finish_run(run_id, "OK", summary, note)
            log.info(
                "run %s complete: %d groups, %d alerts, %d suppressed, %d watched, "
                "%d failed, %d deferred",
                run_id, summary["groups_considered"], alerts_sent,
                summary["suppressed"], summary["watched"],
                summary["groups_failed"], summary["groups_deferred"],
            )
        except Exception as exc:  # noqa: BLE001 - a failed cycle must be recorded
            log.exception("run %s failed", run_id)
            summary["error"] = str(exc)
            self._finish_run(run_id, "FAILED", summary, f"{type(exc).__name__}: {exc}")

        return summary

    def _window(self, now: datetime | None) -> tuple[datetime, datetime]:
        """This cycle's window, widened to cover any gap since the last good one.

        The gap is measured in SQL against the same bound value that
        `_start_run` stores, so both sides go through identical timestamp
        conversion and the difference cannot be skewed by the session time
        zone. Only an OK run moves the watermark: a FAILED cycle did not
        finish reading its window, so the next one must cover it again.
        """
        _, window_end = default_window(self.cfg, now)
        seconds: float | None = None
        try:
            raw = self.db.scalar(
                f"""
                SELECT DATEDIFF('second', MAX(WINDOW_END), %(end)s::TIMESTAMP_NTZ)
                FROM {self.cfg.table("AGENT_RUNS")}
                WHERE STATUS = 'OK'
                """,
                {"end": window_end},
            )
            seconds = float(raw) if raw is not None else None
        except Exception:  # noqa: BLE001 - never let the watermark stop a cycle
            log.exception("could not read the last successful window; using the plain lookback")

        start, end = catch_up_window(self.cfg, window_end, seconds)
        default_start, _ = default_window(self.cfg, window_end)
        if start < default_start:
            log.warning(
                "last successful cycle ended %.0fs ago; widening this window to %s to cover "
                "the gap", seconds or 0, start,
            )
        return start, end

    # -- per-group handling -------------------------------------------------

    def _handle_group(
        self, run_id: str, group: SignalGroup, alerts_so_far: int
    ) -> dict[str, Any]:
        # Guardrail 1: an active suppression short-circuits before inference.
        # Skipping the model here is not just a cost optimisation — it is what
        # makes suppression trustworthy. A suppressed signature cannot be
        # re-escalated by a model having a bad day.
        suppression = self.memory.is_suppressed(group.fingerprint)
        if suppression:
            log.info(
                "%s suppressed (%s); skipping triage",
                group.fingerprint, suppression.get("REASON"),
            )
            self.memory.upsert_fingerprint(
                group.fingerprint, group.source, group.sample_message, group.occurrences
            )
            episode_id = self.memory.record_episode(
                run_id=run_id,
                fingerprint=group.fingerprint,
                source=group.source,
                severity="NOISE",
                title=f"Suppressed: {group.sample_message[:120]}",
                summary=f"Active suppression: {suppression.get('REASON')}",
                likely_cause="",
                action="SUPPRESSED",
                confidence=1.0,
                occurrences=group.occurrences,
                lessons_used=[],
                evidence={"suppression": suppression},
            )
            self.memory.record_outcome(group.fingerprint, "SUPPRESSED")
            return {
                "episode_id": episode_id,
                "fingerprint": group.fingerprint,
                "outcome": "SUPPRESSED",
                "reason": "active suppression",
                "iterations": 0,
                "triaged": False,
            }

        # Triage runs *before* this window is added to FINGERPRINT_STATS, so the
        # history the model reads is what was known beforehand. Counting first
        # meant every signature already had a row by the time the agent looked,
        # and "never seen before" — the strongest novelty signal it has — was
        # unreachable.
        result = self.agent.triage(group)
        decision = result.decision
        self._write_trace(run_id, result.trace)

        try:
            history = self.memory.fingerprint_history(group.fingerprint) or {}
        except Exception:  # noqa: BLE001
            # Unknown is not the same as empty. An empty history reads as
            # "never alerted", which is one of the conditions for allowing a
            # mute — so a failed lookup must be marked, and `_enforce` refuses
            # to suppress on it.
            log.exception("history lookup failed for %s", group.fingerprint)
            history = {"unavailable": True}

        self.memory.upsert_fingerprint(
            group.fingerprint, group.source, group.sample_message, group.occurrences
        )

        evidence = {
            "history": history,
            "lessons_used": decision["lessons_used"],
            "samples": group.samples[:2],
            "degraded": decision.get("degraded", False),
        }

        outcome, reason = self._enforce(group, decision, alerts_so_far, history)

        episode_id = self.memory.record_episode(
            run_id=run_id,
            fingerprint=group.fingerprint,
            source=group.source,
            severity=decision["severity"],
            title=decision["title"],
            summary=decision["summary"],
            likely_cause=decision["likely_cause"],
            action=outcome,
            confidence=decision["confidence"],
            occurrences=group.occurrences,
            lessons_used=decision["lessons_used"],
            evidence=evidence,
        )
        evidence["episode_id"] = episode_id

        if outcome == "ALERTED":
            body = format_body(self.cfg, decision, group, evidence)
            alert = self.notifier.send(
                run_id=run_id,
                episode_id=episode_id,
                fingerprint=group.fingerprint,
                severity=decision["severity"],
                subject=decision["title"],
                body=body,
            )
            reason = f"alert {alert.status.lower()}"
            if alert.status == "FAILED":
                # The episode still says ALERTED — the decision was to alert.
                # Delivery failure is recorded separately in ALERTS so the two
                # are not conflated during review.
                log.error("alert delivery failed for episode %s", episode_id)

        if outcome == "SUPPRESSED" and decision["action"] == "SUPPRESS":
            # Always time-boxed and always clamped. A model-authored mute that
            # turns out to be wrong expires on its own; only a human writes an
            # indefinite one (directly, or via a NOISE verdict in reflect.py).
            hours = decision["suppress_hours"] or self.cfg.max_suppress_hours
            hours = min(int(hours), self.cfg.max_suppress_hours)
            self.memory.suppress(
                group.fingerprint,
                reason=f"agent: {decision['title'][:400]}",
                hours=hours,
            )
            reason = f"{reason}, muted for {hours}h"

        self.memory.record_outcome(group.fingerprint, outcome)

        return {
            "episode_id": episode_id,
            "fingerprint": group.fingerprint,
            "severity": decision["severity"],
            "proposed": decision["action"],
            "outcome": outcome,
            "reason": reason,
            "title": decision["title"],
            "iterations": result.iterations,
            "triaged": True,
        }

    def _enforce(
        self,
        group: SignalGroup,
        decision: dict[str, Any],
        alerts_so_far: int,
        history: dict[str, Any] | None = None,
    ) -> tuple[str, str]:
        """Map the model's proposal to what actually happens."""
        action = decision["action"]
        history = history or {}

        if action == "SUPPRESS":
            # Refuse to mute something the model itself just called serious.
            # A contradictory decision is a confused decision, not a licence.
            if severity_at_least(decision["severity"], self.cfg.min_severity_to_alert):
                return (
                    "WATCHED",
                    f"refused to suppress a {decision['severity']} signature",
                )
            # Written as "not at least" rather than "less than": a confidence
            # that is somehow NaN fails this form and passes the other.
            if not decision["confidence"] >= self.cfg.min_confidence_to_suppress:
                return (
                    "WATCHED",
                    f"confidence {decision['confidence']:.2f} is below the "
                    f"{self.cfg.min_confidence_to_suppress} floor for suppression",
                )
            if history.get("unavailable"):
                return (
                    "WATCHED",
                    "signature history could not be read; refusing to suppress blind",
                )
            # If it has paged before, a human has seen it. Only a human may
            # decide it was noise — that is what the NOISE verdict is for.
            if int(history.get("times_alerted") or 0) > 0:
                return (
                    "WATCHED",
                    "signature has alerted before; suppression needs a human NOISE verdict",
                )
            return "SUPPRESSED", "agent classified as known-benign"

        if action == "WATCH":
            return "WATCHED", "agent recorded without paging"

        # action == ALERT from here on.
        if not severity_at_least(decision["severity"], self.cfg.min_severity_to_alert):
            return (
                "WATCHED",
                f"severity {decision['severity']} is below the "
                f"{self.cfg.min_severity_to_alert} alert floor",
            )

        recent = self.memory.recently_alerted(group.fingerprint)
        if recent:
            return (
                "WATCHED",
                f"already alerted at {recent['SENT_AT']} "
                f"(within the {self.cfg.dedupe_window_minutes}m dedupe window)",
            )

        if alerts_so_far >= self.cfg.max_alerts_per_run:
            log.warning(
                "per-run alert cap (%d) reached; %s downgraded to WATCHED",
                self.cfg.max_alerts_per_run, group.fingerprint,
            )
            return (
                "WATCHED",
                f"per-run alert cap of {self.cfg.max_alerts_per_run} reached",
            )

        return "ALERTED", "passed all guardrails"

    # -- bookkeeping --------------------------------------------------------

    def _start_run(self, run_id: str, start: datetime, end: datetime) -> None:
        self.db.execute(
            f"""
            INSERT INTO {self.cfg.table("AGENT_RUNS")}
                (RUN_ID, STATUS, WINDOW_START, WINDOW_END, MODEL)
            VALUES (%(id)s, 'RUNNING', %(start)s, %(end)s, %(model)s)
            """,
            {"id": run_id, "start": start, "end": end, "model": self.cfg.cortex_model},
        )

    def _finish_run(
        self, run_id: str, status: str, summary: dict[str, Any], error: str | None
    ) -> None:
        self.db.execute(
            f"""
            UPDATE {self.cfg.table("AGENT_RUNS")}
            SET FINISHED_AT = SYSDATE(), STATUS = %(status)s,
                GROUPS_CONSIDERED = %(groups)s, ALERTS_SENT = %(alerts)s,
                ITERATIONS = %(iters)s, ERROR = %(error)s
            WHERE RUN_ID = %(id)s
            """,
            {
                "id": run_id,
                "status": status,
                "groups": summary.get("groups_considered", 0),
                "alerts": summary.get("alerts_sent", 0),
                "iters": summary.get("iterations", 0),
                "error": error,
            },
        )

    def _write_trace(self, run_id: str, trace: list[dict[str, Any]]) -> None:
        """Persist the full reasoning trace.

        Best-effort by design: losing an audit row must never fail a run that
        otherwise succeeded in paging the right person.
        """
        for step, entry in enumerate(trace, 1):
            try:
                self.db.execute(
                    f"""
                    INSERT INTO {self.cfg.table("AGENT_TRACE")}
                        (RUN_ID, STEP, KIND, TOOL_NAME, PAYLOAD, LATENCY_MS)
                    SELECT %(run)s, %(step)s, %(kind)s, %(tool)s,
                           PARSE_JSON(%(payload)s), %(latency)s
                    """,
                    {
                        "run": run_id,
                        "step": step,
                        "kind": entry.get("kind", "UNKNOWN"),
                        "tool": entry.get("tool"),
                        "payload": bounded_json(entry.get("payload", {}), 200_000),
                        "latency": entry.get("latency_ms"),
                    },
                )
            except Exception:  # noqa: BLE001
                log.exception("failed to persist trace step %d for run %s", step, run_id)


def utcnow() -> datetime:
    return datetime.now(UTC)
