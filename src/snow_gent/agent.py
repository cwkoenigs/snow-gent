"""The triage agent loop.

One agent run == one decision about one error fingerprint. Keeping the unit of
work that small is what makes the whole thing tractable: the context stays
small, the trace is readable, credit assignment is unambiguous, and a single bad
decision cannot cascade.

Loop shape (a hand-rolled tool loop, because Cortex exposes completion rather
than a server-side tool runner):

    brief -> model -> {tool call} -> observation -> model -> ... -> {decision}

Guardrails are enforced by the harness, never by the prompt: iteration cap,
truncated observations, strict JSON contract, and — critically — the decision is
returned as data for the caller to act on rather than executed by the model.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any

from snow_core.env import clamp

from .collect import SignalGroup
from .config import Config
from .cortex import Cortex
from .memory import Lesson, Memory
from .skills import SkillLibrary
from .tools import ToolRegistry

log = logging.getLogger(__name__)

VALID_SEVERITIES = {"CRITICAL", "HIGH", "MEDIUM", "LOW", "NOISE"}
VALID_ACTIONS = {"ALERT", "SUPPRESS", "WATCH"}


SYSTEM_PROMPT = """\
You are snow-gent, an on-call triage agent for a Snowflake data platform. You \
look at one distinct error signature at a time and decide whether a human needs \
to be woken up.

Your judgement is measured on one thing: would the person you paged agree it was \
worth paging them? Both failure modes are real. Missing a broken production \
pipeline is bad. Paging someone at 3am about a retryable warehouse hiccup is \
also bad, and it is worse than it looks, because it teaches them to ignore you.

## How to think about a signal

1. Is this new, or has it been happening for months? Novelty is signal.
2. Is it self-healing? Retries, auto-resume, and transient network faults \
usually resolve without anyone.
3. What is downstream? A failing task that blocks a dependency chain matters far \
more than the same task failing in isolation.
4. Does a learned lesson apply? Lessons in your brief were retrieved because \
they resemble this situation. They are prior experience, not orders — a lesson \
with a poor track record or a loose match deserves less weight, and you should \
say so in your reasoning when you set it aside.
5. What evidence would change your mind? Go get it with a tool rather than \
guessing.

## Skills

These are procedures for specific classes of problem. Load one with the \
`load_skill` tool when the description matches what you are looking at:

{skill_catalogue}

## Tools

{tool_specs}

## Output contract

Every reply must be a single JSON object, nothing else. No prose outside the \
JSON, no markdown fence.

To use a tool:
{{"thought": "why you need this", "tool": "<name>", "args": {{...}}}}

To finish:
{{"thought": "how you reached this",
  "decision": {{
    "severity": "CRITICAL|HIGH|MEDIUM|LOW|NOISE",
    "action": "ALERT|SUPPRESS|WATCH",
    "title": "one line, specific, no filler",
    "summary": "2-4 sentences: what is broken and what it affects",
    "likely_cause": "your best explanation, or 'unknown' if you genuinely cannot tell",
    "recommended_actions": ["concrete first step", "..."],
    "confidence": 0.0-1.0,
    "lessons_used": ["lesson ids that actually changed your call"],
    "suppress_hours": null
  }}}}

Rules for the decision:
- ALERT means a human is contacted now. Reserve it for things that are broken \
and will not fix themselves.
- SUPPRESS means known-benign; set `suppress_hours` to how long you expect the \
noise to last. A mute you write always expires: null, or anything longer than the \
configured maximum, is shortened to that maximum.
- WATCH means "real but not yet worth a page" — it is recorded and will be \
reconsidered as it recurs. When genuinely uncertain, WATCH is the right answer, \
not ALERT.
- `lessons_used` must list only lessons that actually changed your decision. \
Listing lessons you ignored corrupts the feedback loop that scores them.
- Be honest with `confidence`. Low-confidence ALERTs get reviewed and, if wrong, \
teach the system to trust that reasoning less.
"""


@dataclass
class AgentResult:
    decision: dict[str, Any]
    iterations: int
    trace: list[dict[str, Any]] = field(default_factory=list)
    lessons_offered: list[Lesson] = field(default_factory=list)
    error: str | None = None


class TriageAgent:
    def __init__(
        self,
        cfg: Config,
        cortex: Cortex,
        memory: Memory,
        registry: ToolRegistry,
        skills: SkillLibrary,
    ) -> None:
        self.cfg = cfg
        self.cortex = cortex
        self.memory = memory
        self.registry = registry
        self.skills = skills
        self._system = SYSTEM_PROMPT.format(
            skill_catalogue=skills.catalogue(),
            tool_specs=registry.describe(),
        )

    def triage(self, group: SignalGroup) -> AgentResult:
        # Memory lookups run Cortex embeddings, so they fail for the same
        # reasons the model call does. Degrade to no-memory triage rather than
        # letting one lookup abort the cycle and discard every remaining group —
        # a triage without lessons is worse than one with them, and far better
        # than none at all.
        try:
            lessons = self.memory.recall(
                f"{group.source} {group.scope} {group.sample_message}"
            )
        except Exception:  # noqa: BLE001
            log.exception("lesson recall failed for %s; triaging without memory", group.fingerprint)
            lessons = []

        try:
            history = self.memory.fingerprint_history(group.fingerprint) or {
                "is_new": True,
                "note": "never seen before",
            }
        except Exception:  # noqa: BLE001
            log.exception("history lookup failed for %s", group.fingerprint)
            history = {"unavailable": True, "note": "signature history could not be read"}

        brief = {
            "signal": group.to_brief(),
            "signature_history": history,
            "retrieved_lessons": [ls.to_prompt() for ls in lessons],
            "sample_records": group.samples[:2],
            "guidance": (
                "Investigate with tools if the brief is not enough, then return a "
                "decision. You have at most "
                f"{self.cfg.max_iterations} steps."
            ),
        }

        messages: list[dict[str, str]] = [
            {"role": "user", "content": json.dumps(brief, default=str, indent=2)}
        ]
        trace: list[dict[str, Any]] = [{"kind": "BRIEF", "payload": brief}]

        for iteration in range(1, self.cfg.max_iterations + 1):
            started = time.monotonic()
            try:
                reply = self.cortex.complete_json(self._system, messages)
            except Exception as exc:  # noqa: BLE001 - one bad group must not kill the run
                log.exception("model call failed on iteration %d", iteration)
                trace.append({"kind": "ERROR", "payload": {"error": str(exc)}})
                return AgentResult(
                    decision=_fallback_decision(group, f"model call failed: {exc}"),
                    iterations=iteration,
                    trace=trace,
                    lessons_offered=lessons,
                    error=str(exc),
                )
            latency_ms = int((time.monotonic() - started) * 1000)

            thought = str(reply.get("thought", ""))[:2000]

            if "decision" in reply:
                decision = _normalise_decision(reply["decision"], group, lessons)
                trace.append(
                    {
                        "kind": "FINAL",
                        "payload": {"thought": thought, "decision": decision},
                        "latency_ms": latency_ms,
                    }
                )
                return AgentResult(decision, iteration, trace, lessons)

            tool_name = reply.get("tool")
            if not tool_name:
                # Neither a tool call nor a decision. Nudge once rather than
                # spending the whole budget on a confused model.
                trace.append({"kind": "ERROR", "payload": {"malformed_reply": reply}})
                messages.append({"role": "assistant", "content": json.dumps(reply)[:2000]})
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "Your reply had neither a 'tool' nor a 'decision' key. "
                            "Return one of the two documented shapes."
                        ),
                    }
                )
                continue

            args = reply.get("args") or {}
            trace.append(
                {
                    "kind": "TOOL_CALL",
                    "tool": tool_name,
                    "payload": {"thought": thought, "args": args},
                    "latency_ms": latency_ms,
                }
            )
            log.info("iteration %d: %s(%s)", iteration, tool_name, list(args))

            observation = self.registry.call(str(tool_name), args)
            observation_json = json.dumps(observation, default=str)[:12_000]
            trace.append(
                {"kind": "TOOL_RESULT", "tool": tool_name, "payload": {"result": observation}}
            )

            messages.append({"role": "assistant", "content": json.dumps(reply)[:4000]})
            messages.append(
                {
                    "role": "user",
                    "content": f"Result of {tool_name}:\n{observation_json}",
                }
            )

        # Budget exhausted. Fail closed to WATCH: record it, do not page on it.
        log.warning(
            "iteration budget exhausted for %s without a decision", group.fingerprint
        )
        trace.append({"kind": "ERROR", "payload": {"error": "iteration budget exhausted"}})
        return AgentResult(
            decision=_fallback_decision(
                group, "reached the iteration limit without reaching a conclusion"
            ),
            iterations=self.cfg.max_iterations,
            trace=trace,
            lessons_offered=lessons,
            error="iteration budget exhausted",
        )


def _fallback_decision(group: SignalGroup, reason: str) -> dict[str, Any]:
    """What we do when the agent cannot decide.

    WATCH, not ALERT. An agent that pages on its own failures becomes the
    loudest source of noise on the platform.
    """
    return {
        "severity": "MEDIUM",
        "action": "WATCH",
        "title": f"Untriaged: {group.sample_message[:120]}",
        "summary": (
            f"The agent could not complete triage ({reason}). "
            f"{group.occurrences} occurrence(s) recorded from {group.source} "
            f"for review."
        ),
        "likely_cause": "unknown",
        "recommended_actions": ["Review this fingerprint manually."],
        "confidence": 0.0,
        "lessons_used": [],
        "suppress_hours": None,
        "degraded": True,
    }


def _normalise_decision(
    raw: Any, group: SignalGroup, lessons: list[Lesson]
) -> dict[str, Any]:
    """Coerce the model's decision into the shape the harness relies on.

    Anything the model gets wrong here is corrected toward the safe end: an
    unrecognised severity becomes MEDIUM, an unrecognised action becomes WATCH,
    and a claimed lesson that was never offered is dropped.
    """
    if not isinstance(raw, dict):
        return _fallback_decision(group, "decision was not an object")

    severity = str(raw.get("severity", "")).strip().upper()
    if severity not in VALID_SEVERITIES:
        log.warning("model returned unknown severity %r; defaulting to MEDIUM", severity)
        severity = "MEDIUM"

    action = str(raw.get("action", "")).strip().upper()
    if action not in VALID_ACTIONS:
        log.warning("model returned unknown action %r; defaulting to WATCH", action)
        action = "WATCH"

    # Every field below is read defensively. This function runs outside the
    # loop's try/except, so a TypeError here does not degrade one decision — it
    # aborts the cycle. A model that returns `"lessons_used": 3` must cost us
    # that field, not the run.
    offered = {ls.lesson_id for ls in lessons}
    claimed = raw.get("lessons_used")
    if not isinstance(claimed, list):
        claimed = []
    used = [lid for lid in claimed if isinstance(lid, str) and lid in offered]
    if len(used) != len(claimed):
        log.debug("dropped %d lesson id(s) that were never offered", len(claimed) - len(used))

    # NaN and infinity are valid in the JSON Python parses, and NaN compares
    # False against everything — including the suppression confidence floor.
    confidence = clamp(raw.get("confidence", 0.5), 0.0, 1.0, default=0.5)

    suppress_hours = raw.get("suppress_hours")
    if suppress_hours is not None:
        try:
            suppress_hours = max(int(suppress_hours), 1)
        except (TypeError, ValueError, OverflowError):
            # OverflowError: int(float("inf")). An unparseable duration falls
            # back to None, which the runner clamps to the configured maximum.
            suppress_hours = None

    steps = raw.get("recommended_actions")
    if isinstance(steps, str):
        steps = [steps]
    elif not isinstance(steps, list):
        steps = []
    steps = [str(s)[:500] for s in steps][:6]

    # One line: the title becomes an email subject, and a newline in a subject
    # is at best a rejected send and at worst a header the model wrote.
    title = " ".join(str(raw.get("title") or "").split())[:300]

    return {
        "severity": severity,
        "action": action,
        "title": title or " ".join(group.sample_message[:120].split()),
        "summary": str(raw.get("summary") or "")[:4000],
        "likely_cause": str(raw.get("likely_cause") or "unknown")[:2000],
        "recommended_actions": steps,
        "confidence": confidence,
        "lessons_used": used,
        "suppress_hours": suppress_hours,
        "degraded": False,
    }
