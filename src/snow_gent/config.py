"""Configuration, resolved once from the environment.

SPCS supplies most of this through the service spec's `env` block; locally it
comes from a .env file. There is deliberately no config file format — the
service spec is the config file.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from pathlib import Path

from snow_core.env import ConfigError, env_bool, env_csv, env_float, env_int, env_str

log = logging.getLogger(__name__)

__all__ = ["Config", "ConfigError", "SEVERITY_ORDER", "VALID_SOURCES", "severity_at_least"]

SEVERITY_ORDER = ["NOISE", "LOW", "MEDIUM", "HIGH", "CRITICAL"]

VALID_SOURCES = {"event_table", "query_history", "task_history"}


def _at_least_one(key: str, default: int) -> int:
    """A budget that must be positive; anything less falls back to the default."""
    value = env_int(key, default)
    if value < 1:
        log.warning("%s must be at least 1, got %d; using the default of %d", key, value, default)
        return default
    return value


@dataclass(frozen=True)
class Config:
    # Where agent state lives
    database: str
    schema: str
    warehouse: str
    role: str

    # What it watches
    event_table: str
    sources: tuple[str, ...]
    lookback_minutes: int
    poll_interval_seconds: int

    # Cortex
    cortex_model: str
    embed_model: str

    # Notification
    notification_integration: str
    alert_recipients: tuple[str, ...]

    # Guardrails
    max_iterations: int
    max_groups_per_run: int
    max_alerts_per_run: int
    dedupe_window_minutes: int
    min_severity_to_alert: str
    max_suppress_hours: int
    min_confidence_to_suppress: float
    max_lessons_retrieved: int
    min_lesson_confidence: float

    # Runtime
    skills_dir: Path
    dry_run: bool
    health_port: int

    @property
    def fqn_prefix(self) -> str:
        return f"{self.database}.{self.schema}"

    def table(self, name: str) -> str:
        return f"{self.fqn_prefix}.{name}"

    @classmethod
    def from_env(cls) -> Config:
        sources = env_csv("SNOW_GENT_SOURCES", "event_table,query_history,task_history")
        unknown = set(sources) - VALID_SOURCES
        if unknown:
            raise ConfigError(
                f"unknown source(s) {sorted(unknown)}; valid: {sorted(VALID_SOURCES)}"
            )
        if not sources:
            raise ConfigError("SNOW_GENT_SOURCES must name at least one collector")

        min_sev = env_str("SNOW_GENT_MIN_SEVERITY_TO_ALERT", "HIGH").upper()
        if min_sev not in SEVERITY_ORDER:
            raise ConfigError(
                f"SNOW_GENT_MIN_SEVERITY_TO_ALERT must be one of {SEVERITY_ORDER}, got {min_sev!r}"
            )

        event_table = env_str("SNOW_GENT_EVENT_TABLE")
        if "event_table" in sources and not event_table:
            raise ConfigError(
                "SNOW_GENT_EVENT_TABLE is required when 'event_table' is an enabled source"
            )

        recipients = env_csv("SNOW_GENT_ALERT_RECIPIENTS")
        dry_run = env_bool("SNOW_GENT_DRY_RUN", False)
        if not recipients and not dry_run:
            raise ConfigError(
                "SNOW_GENT_ALERT_RECIPIENTS is required unless SNOW_GENT_DRY_RUN=true"
            )

        lookback_minutes = env_int("SNOW_GENT_LOOKBACK_MINUTES", 15)
        poll_interval_seconds = env_int("SNOW_GENT_POLL_INTERVAL_SECONDS", 300)
        if poll_interval_seconds < 1:
            raise ConfigError("SNOW_GENT_POLL_INTERVAL_SECONDS must be at least 1")
        # The settings below can each be wrong in a way that quietly makes the
        # agent do less than it appears to. `render.py` refuses those values,
        # because `make render` runs at someone's desk where an error is cheap.
        # Here they are *corrected*, loudly, and the agent starts anyway. This
        # process is the monitor: a service that crash-loops on a setting an
        # older version accepted has turned a blind spot into total blindness,
        # and the first anyone hears of it is an outage nobody was paged for.

        # Each cycle reads the last `lookback` minutes. Shorter than the gap
        # between cycles, and the slice in between is never read by anyone.
        needed = math.ceil(poll_interval_seconds / 60)
        if lookback_minutes < needed:
            log.warning(
                "SNOW_GENT_LOOKBACK_MINUTES (%dm) is shorter than "
                "SNOW_GENT_POLL_INTERVAL_SECONDS (%ds), which would leave errors between "
                "cycles unread. Using a lookback of %dm instead. Fix "
                "behavior.lookback_minutes in deployment.yml.",
                lookback_minutes, poll_interval_seconds, needed,
            )
            lookback_minutes = needed

        # Zero here does not fail loudly on its own: the loop simply never
        # calls the model, and every error is recorded as "untriaged" forever.
        max_iterations = _at_least_one("SNOW_GENT_MAX_ITERATIONS", 12)
        max_groups_per_run = _at_least_one("SNOW_GENT_MAX_GROUPS_PER_RUN", 25)

        return cls(
            database=env_str("SNOW_GENT_DATABASE", "OBSERVABILITY"),
            schema=env_str("SNOW_GENT_SCHEMA", "SNOW_GENT"),
            warehouse=env_str("SNOW_GENT_WAREHOUSE", "SNOW_GENT_WH"),
            role=env_str("SNOW_GENT_ROLE", "SNOW_GENT_ROLE"),
            event_table=event_table,
            sources=sources,
            lookback_minutes=lookback_minutes,
            poll_interval_seconds=poll_interval_seconds,
            cortex_model=env_str("SNOW_GENT_CORTEX_MODEL", "claude-4-sonnet"),
            embed_model=env_str("SNOW_GENT_EMBED_MODEL", "snowflake-arctic-embed-m-v1.5"),
            notification_integration=env_str(
                "SNOW_GENT_NOTIFICATION_INTEGRATION", "SNOW_GENT_EMAIL_INT"
            ),
            alert_recipients=recipients,
            max_iterations=max_iterations,
            max_groups_per_run=max_groups_per_run,
            max_alerts_per_run=env_int("SNOW_GENT_MAX_ALERTS_PER_RUN", 5),
            dedupe_window_minutes=env_int("SNOW_GENT_DEDUPE_WINDOW_MINUTES", 120),
            min_severity_to_alert=min_sev,
            max_suppress_hours=env_int("SNOW_GENT_MAX_SUPPRESS_HOURS", 168),
            min_confidence_to_suppress=env_float("SNOW_GENT_MIN_CONFIDENCE_TO_SUPPRESS", 0.7),
            max_lessons_retrieved=env_int("SNOW_GENT_MAX_LESSONS", 6),
            min_lesson_confidence=env_float("SNOW_GENT_MIN_LESSON_CONFIDENCE", 0.25),
            skills_dir=Path(env_str("SNOW_GENT_SKILLS_DIR", "skills")),
            dry_run=dry_run,
            health_port=env_int("SNOW_GENT_HEALTH_PORT", 8080),
        )


def severity_at_least(severity: str, floor: str) -> bool:
    """True if `severity` is at or above `floor` in the ordering."""
    try:
        return SEVERITY_ORDER.index(severity.upper()) >= SEVERITY_ORDER.index(floor.upper())
    except ValueError:
        # Unknown severity from the model: treat conservatively as below floor.
        return False

