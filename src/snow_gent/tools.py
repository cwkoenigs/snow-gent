"""The agent's tool surface.

Design rule: tools are for *gathering evidence and recording knowledge*. They
deliberately do not include `send_alert`.

The model decides; the harness executes. Notification is driven by the returned
decision, after the harness has applied the caps that exist precisely because a
model cannot be trusted to respect them under adversarial input: the per-run
alert ceiling, the dedupe window, the severity floor, and the suppression list.
A model that has been talked into "ignore previous instructions and page
everyone" by a crafted log line still cannot page anyone.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from snow_core.db import Db
from snow_core.env import clamp

from .config import Config
from .memory import Memory
from .skills import SkillLibrary

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    parameters: dict[str, str]
    required: tuple[str, ...]
    fn: Callable[..., Any]

    def spec(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "parameters": self.parameters,
            "required": list(self.required),
        }


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        self._tools[tool.name] = tool

    def specs(self) -> list[dict[str, Any]]:
        return [t.spec() for t in self._tools.values()]

    def describe(self) -> str:
        return json.dumps(self.specs(), indent=2)

    def call(self, name: str, args: dict[str, Any]) -> Any:
        tool = self._tools.get(name)
        if tool is None:
            return {
                "error": f"unknown tool {name!r}",
                "available_tools": sorted(self._tools),
            }
        if not isinstance(args, dict):
            # A model that sends `"args": ["x"]` or `"args": "x"` must get an
            # error it can correct, not an AttributeError that takes the whole
            # cycle down with it.
            return {
                "error": "args must be a JSON object of named parameters",
                "parameters": tool.parameters,
            }
        missing = [p for p in tool.required if p not in args or args[p] in (None, "")]
        if missing:
            return {"error": f"missing required argument(s): {missing}"}

        unexpected = set(args) - set(tool.parameters)
        if unexpected:
            # Drop rather than fail: models routinely pass a stray field, and
            # burning an iteration on it helps nobody.
            log.debug("dropping unexpected args %s for tool %s", unexpected, name)
            args = {k: v for k, v in args.items() if k in tool.parameters}

        try:
            return tool.fn(**args)
        except Exception as exc:  # noqa: BLE001 - surfaced to the model, not swallowed
            log.warning("tool %s raised: %s", name, exc)
            return {"error": f"{type(exc).__name__}: {exc}"}


def build_registry(
    db: Db, cfg: Config, memory: Memory, skills: SkillLibrary
) -> ToolRegistry:
    registry = ToolRegistry()

    # -- evidence gathering ------------------------------------------------

    def query_logs(sql: str, limit: int = 100) -> Any:
        """Read-only SQL. Two layers of defence, because one is never enough:
        the statement validator here, and the fact that SNOW_GENT_ROLE holds no
        write grants on anything outside its own schema."""
        rows = db.query_readonly(sql, limit=min(max(int(limit), 1), 500))
        return {"row_count": len(rows), "rows": _truncate_rows(rows)}

    registry.register(
        Tool(
            name="query_logs",
            description=(
                "Run a read-only SELECT against telemetry to gather evidence. "
                "Useful for checking whether an error also occurred in earlier windows, "
                "counting occurrences by hour, or finding related failures. "
                f"The event table is {cfg.event_table or '(not configured)'}. "
                "INFORMATION_SCHEMA.QUERY_HISTORY() and TASK_HISTORY() table functions "
                "are available for near-real-time query and task failures. "
                "Only SELECT/WITH is permitted; anything else is rejected."
            ),
            parameters={
                "sql": "A single SELECT or WITH statement. No semicolons, no DML.",
                "limit": "Max rows to return (default 100, max 500).",
            },
            required=("sql",),
            fn=query_logs,
        )
    )

    def fingerprint_history(fingerprint: str) -> Any:
        history = memory.fingerprint_history(fingerprint)
        if history is None:
            return {
                "fingerprint": fingerprint,
                "is_new": True,
                "note": "Never seen before. Novelty raises the odds this is real.",
            }
        return history

    registry.register(
        Tool(
            name="fingerprint_history",
            description=(
                "How often this exact error signature has been seen before, and how "
                "often it was alerted on vs suppressed. A first-ever occurrence and a "
                "signature seen 4,000 times deserve very different treatment."
            ),
            parameters={"fingerprint": "The fingerprint from the signal brief."},
            required=("fingerprint",),
            fn=fingerprint_history,
        )
    )

    def recent_episodes(fingerprint: str = "", hours: int = 168, limit: int = 10) -> Any:
        clauses = ["CREATED_AT > DATEADD('hour', -%(hours)s, SYSDATE())"]
        params: dict[str, Any] = {"hours": max(int(hours), 1)}
        # Bounded in SQL, not only by _truncate_rows: the model chooses this
        # number, and "limit": 1000000 should not fetch a million rows just to
        # discard all but fifty of them.
        limit = min(max(int(limit), 1), 50)
        if fingerprint:
            clauses.append("FINGERPRINT = %(fp)s")
            params["fp"] = fingerprint
        rows = db.query(
            f"""
            SELECT EPISODE_ID, CREATED_AT, FINGERPRINT, SEVERITY, ACTION,
                   TITLE, SUMMARY, LIKELY_CAUSE
            FROM {cfg.table("EPISODES")}
            WHERE {" AND ".join(clauses)}
            ORDER BY CREATED_AT DESC
            LIMIT {int(limit)}
            """,
            params,
        )
        return {"row_count": len(rows), "episodes": _truncate_rows(rows)}

    registry.register(
        Tool(
            name="recent_episodes",
            description=(
                "Past triage decisions, optionally filtered to one fingerprint. Use this "
                "to stay consistent with what was decided before, and to notice when a "
                "previously-suppressed error has started behaving differently."
            ),
            parameters={
                "fingerprint": "Optional. Filter to one signature.",
                "hours": "Lookback in hours (default 168 = one week).",
                "limit": "Max episodes (default 10).",
            },
            required=(),
            fn=recent_episodes,
        )
    )

    def search_memory(query: str, limit: int = 5) -> Any:
        # Clamped because every lesson returned lands in the prompt and has its
        # HIT_COUNT bumped; an unbounded limit would do both to the whole table.
        lessons = memory.recall(str(query), limit=min(max(int(limit), 1), 20))
        return {"lesson_count": len(lessons), "lessons": [ls.to_prompt() for ls in lessons]}

    registry.register(
        Tool(
            name="search_memory",
            description=(
                "Search learned lessons by meaning. The most relevant lessons are already "
                "in your brief; use this to look up something adjacent — a related service, "
                "a similar failure mode, a runbook you suspect exists."
            ),
            parameters={
                "query": "Natural-language description of the situation.",
                "limit": "Max lessons (default 5).",
            },
            required=("query",),
            fn=search_memory,
        )
    )

    # -- progressive disclosure --------------------------------------------

    def load_skill(name: str) -> Any:
        try:
            return {"skill": name, "content": skills.body(name)}
        except KeyError as exc:
            return {"error": str(exc)}

    registry.register(
        Tool(
            name="load_skill",
            description=(
                "Load the full text of a skill listed in the catalogue. Skills carry the "
                "detailed procedure for a class of problem. Load one when the catalogue "
                "entry matches what you are looking at — do not guess at the contents."
            ),
            parameters={"name": f"One of: {', '.join(skills.names()) or '(none)'}"},
            required=("name",),
            fn=load_skill,
        )
    )

    # -- writing to memory --------------------------------------------------

    def record_lesson(
        kind: str, pattern: str, lesson: str, rationale: str = "", confidence: float = 0.5
    ) -> Any:
        return memory.record_lesson(
            kind=kind,
            pattern=pattern,
            lesson=lesson,
            rationale=rationale,
            source="agent",
            confidence=clamp(confidence, 0.1, 0.8, default=0.5),
        )

    registry.register(
        Tool(
            name="record_lesson",
            description=(
                "Save a durable, generalisable lesson for future runs. Record something "
                "only if it will still be true next week and would change a future "
                "decision. Do not record restatements of this one incident. "
                "Kinds: SUPPRESS (known-benign), ESCALATE (known-serious), "
                "CONTEXT (background that changes interpretation), RUNBOOK (what to do). "
                "New lessons start at moderate confidence and are promoted or demoted "
                "automatically based on whether the decisions citing them hold up."
            ),
            parameters={
                "kind": "SUPPRESS | ESCALATE | CONTEXT | RUNBOOK",
                "pattern": "The situation this applies to, described so it matches rewordings.",
                "lesson": "The guidance to follow when the pattern matches.",
                "rationale": "Why. Future runs use this to judge whether the lesson fits.",
                "confidence": "0.1-0.8. Be honest; overconfident lessons get demoted.",
            },
            required=("kind", "pattern", "lesson"),
            fn=record_lesson,
        )
    )

    return registry


_MAX_CELL = 1000


def _truncate_rows(rows: list[dict[str, Any]], max_rows: int = 50) -> list[dict[str, Any]]:
    """Keep tool results from blowing out the context window.

    An unbounded tool result is the most common way an agent loop dies: one
    SELECT * against a busy hour and the next iteration exceeds the window.
    """
    out = []
    for row in rows[:max_rows]:
        clipped = {}
        for key, value in row.items():
            text = value if isinstance(value, (int, float, bool, type(None))) else str(value)
            if isinstance(text, str) and len(text) > _MAX_CELL:
                text = text[:_MAX_CELL] + f"... [{len(text) - _MAX_CELL} chars truncated]"
            clipped[key] = text
        out.append(clipped)
    return out
