"""Alert delivery via Snowflake's email notification integration.

No egress, no webhook secret, no third-party dependency in the incident path —
which matters, because an alerting channel that depends on the thing being
monitored is not an alerting channel.

Every send is recorded in ALERTS, including dry-run and failed sends, so the
record of "what would we have paged on" survives independently of any mailbox.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from typing import Any

from snow_core.db import Db

from .config import Config

log = logging.getLogger(__name__)


@dataclass
class AlertResult:
    alert_id: str
    status: str  # SENT | DRY_RUN | FAILED
    error: str | None = None


class Notifier:
    def __init__(self, db: Db, cfg: Config) -> None:
        self.db = db
        self.cfg = cfg

    def send(
        self,
        *,
        run_id: str,
        episode_id: str,
        fingerprint: str,
        severity: str,
        subject: str,
        body: str,
    ) -> AlertResult:
        alert_id = f"A-{uuid.uuid4().hex[:12]}"
        recipients = ",".join(self.cfg.alert_recipients)
        full_subject = f"[snow-gent][{severity}] {subject}"[:200]

        if self.cfg.dry_run:
            log.info("DRY RUN — would send %r to %s", full_subject, recipients)
            self._record(alert_id, run_id, episode_id, fingerprint, severity,
                         full_subject, body, recipients, "DRY_RUN", None)
            return AlertResult(alert_id, "DRY_RUN")

        try:
            self.db.execute(
                "CALL SYSTEM$SEND_EMAIL(%(integration)s, %(to)s, %(subject)s, %(body)s)",
                {
                    "integration": self.cfg.notification_integration,
                    "to": recipients,
                    "subject": full_subject,
                    "body": body,
                },
            )
            status, error = "SENT", None
            log.info("sent alert %s to %s", alert_id, recipients)
        except Exception as exc:  # noqa: BLE001 - a failed page must be recorded, not raised
            status, error = "FAILED", f"{type(exc).__name__}: {exc}"
            log.error("failed to send alert %s: %s", alert_id, error)

        self._record(alert_id, run_id, episode_id, fingerprint, severity,
                     full_subject, body, recipients, status, error)
        return AlertResult(alert_id, status, error)

    def _record(
        self, alert_id: str, run_id: str, episode_id: str, fingerprint: str,
        severity: str, subject: str, body: str, recipients: str,
        status: str, error: str | None,
    ) -> None:
        try:
            self.db.execute(
                f"""
                INSERT INTO {self.cfg.table("ALERTS")}
                    (ALERT_ID, RUN_ID, EPISODE_ID, FINGERPRINT, SEVERITY,
                     SUBJECT, BODY, RECIPIENTS, STATUS, ERROR)
                VALUES (%(id)s, %(run)s, %(ep)s, %(fp)s, %(sev)s,
                        %(subject)s, %(body)s, %(to)s, %(status)s, %(error)s)
                """,
                {
                    "id": alert_id, "run": run_id, "ep": episode_id, "fp": fingerprint,
                    "sev": severity, "subject": subject, "body": body[:100_000],
                    "to": recipients, "status": status, "error": error,
                },
            )
        except Exception:  # noqa: BLE001
            log.exception("failed to record alert %s in ALERTS", alert_id)


def format_body(
    cfg: Config, decision: dict[str, Any], group: Any, evidence: dict[str, Any]
) -> str:
    """Compose the alert body.

    Ordered for someone reading it on a phone at 3am: what happened, how bad,
    what to do, then the supporting detail they can skip.
    """
    lines: list[str] = []
    lines.append(decision.get("summary", "").strip())
    lines.append("")
    lines.append(f"Severity      : {decision.get('severity', 'UNKNOWN')}")
    lines.append(f"Confidence    : {decision.get('confidence', 0)}")
    lines.append(f"Occurrences   : {group.occurrences} in this window")
    lines.append(f"Source        : {group.source}")
    if group.scope:
        lines.append(f"Scope         : {group.scope}")
    lines.append(f"First seen    : {group.first_seen.isoformat()}")
    lines.append(f"Last seen     : {group.last_seen.isoformat()}")
    lines.append("")

    cause = (decision.get("likely_cause") or "").strip()
    if cause:
        lines.append("Likely cause")
        lines.append("------------")
        lines.append(cause)
        lines.append("")

    steps = decision.get("recommended_actions") or []
    if steps:
        lines.append("Suggested next steps")
        lines.append("--------------------")
        lines.extend(f"  {i}. {step}" for i, step in enumerate(steps, 1))
        lines.append("")

    lines.append("Sample error")
    lines.append("------------")
    lines.append(group.sample_message[:2000])
    lines.append("")

    if "history" in evidence:
        history = evidence["history"] or {}
        lines.append("Signature history")
        lines.append("-----------------")
        if history.get("unavailable"):
            lines.append("  could not be read this cycle")
        elif history:
            lines.append(f"  total seen      : {history.get('total_seen', 0)}")
            lines.append(f"  times alerted   : {history.get('times_alerted', 0)}")
            lines.append(f"  times suppressed: {history.get('times_suppressed', 0)}")
        else:
            # Worth saying outright: a first occurrence is the single most
            # useful fact for whoever is deciding whether to get out of bed.
            lines.append("  first time this signature has been seen")
        lines.append("")

    lessons = evidence.get("lessons_used") or []
    if lessons:
        lines.append(f"Lessons applied : {', '.join(lessons)}")

    lines.append(f"Fingerprint     : {group.fingerprint}")
    lines.append(f"Episode         : {evidence.get('episode_id', '-')}")
    lines.append("")
    # Fully qualified from config, not hardcoded: a second environment renders
    # a different schema, and a feedback link pointing at the wrong one silently
    # sends every verdict to the other deployment's learning loop.
    lines.append("Was this useful? Teach the agent:")
    lines.append(
        f"  CALL {cfg.table('SUBMIT_FEEDBACK')}("
        f"'{evidence.get('episode_id', '<episode_id>')}', 'USEFUL'|'NOISE', 'why');"
    )
    return "\n".join(lines)
