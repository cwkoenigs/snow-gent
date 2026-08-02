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
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from .agent import TriageAgent
from .collect import SignalGroup, collect, default_window
from .config import Config, severity_at_least
from .cortex import Cortex
from .db import Db
from .memory import Memory
from .notify import Notifier, format_body
from .skills import SkillLibrary
from .tools import build_registry

log = logging.getLogger(__name__)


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
        window_start, window_end = default_window(self.cfg, now)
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
            "alerts_sent": 0,
            "suppressed": 0,
            "watched": 0,
            "iterations": 0,
            "episodes": [],
        }

        try:
            groups = collect(self.db, self.cfg, window_start, window_end)
            if len(groups) > self.cfg.max_groups_per_run:
                log.warning(
                    "%d groups collected; triaging the %d largest and deferring the rest "
                    "to the next cycle",
                    len(groups), self.cfg.max_groups_per_run,
                )
                groups = groups[: self.cfg.max_groups_per_run]

            alerts_sent = 0
            for group in groups:
                summary["groups_considered"] += 1
                result = self._handle_group(run_id, group, alerts_sent)
                summary["episodes"].append(result)
                summary["iterations"] += result.get("iterations", 0)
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

            self._finish_run(run_id, "OK", summary, None)
            log.info(
                "run %s complete: %d groups, %d alerts, %d suppressed, %d watched",
                run_id, summary["groups_considered"], alerts_sent,
                summary["suppressed"], summary["watched"],
            )
        except Exception as exc:  # noqa: BLE001 - a failed cycle must be recorded
            log.exception("run %s failed", run_id)
            self._finish_run(run_id, "FAILED", summary, f"{type(exc).__name__}: {exc}")
            summary["error"] = str(exc)

        return summary

    # -- per-group handling -------------------------------------------------

    def _handle_group(
        self, run_id: str, group: SignalGroup, alerts_so_far: int
    ) -> dict[str, Any]:
        self.memory.upsert_fingerprint(
            group.fingerprint, group.source, group.sample_message, group.occurrences
        )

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
            }

        result = self.agent.triage(group)
        decision = result.decision
        self._write_trace(run_id, result.trace)

        history = self.memory.fingerprint_history(group.fingerprint) or {}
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
            if decision["confidence"] < self.cfg.min_confidence_to_suppress:
                return (
                    "WATCHED",
                    f"confidence {decision['confidence']:.2f} is below the "
                    f"{self.cfg.min_confidence_to_suppress} floor for suppression",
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
                        "payload": json.dumps(entry.get("payload", {}), default=str)[:200_000],
                        "latency": entry.get("latency_ms"),
                    },
                )
            except Exception:  # noqa: BLE001
                log.exception("failed to persist trace step %d for run %s", step, run_id)


def utcnow() -> datetime:
    return datetime.now(UTC)
