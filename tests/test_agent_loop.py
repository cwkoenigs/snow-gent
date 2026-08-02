"""End-to-end exercise of the triage loop against a scripted model.

No Snowflake connection required. The model, memory, and tools are stubs, which
means these tests pin the *loop mechanics* — tool dispatch, observation
feeding, iteration accounting, and the failure paths — independently of whether
Cortex is reachable.
"""

from datetime import UTC, datetime

import pytest

from snow_gent.agent import TriageAgent
from snow_gent.collect import SignalGroup
from snow_gent.skills import SkillLibrary
from snow_gent.tools import Tool, ToolRegistry


@pytest.fixture
def cfg(make_config):
    return make_config(max_iterations=5)


@pytest.fixture
def group():
    now = datetime(2026, 8, 1, 2, 15, tzinfo=UTC)
    return SignalGroup(
        fingerprint="fp-1", source="task_history", scope="D.S.LOAD_ORDERS",
        sample_message="Task LOAD_ORDERS failed: object does not exist",
        occurrences=4, first_seen=now, last_seen=now,
    )


class StubCortex:
    """Replays a scripted list of model replies."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = 0

    def complete_json(self, system, messages, **kwargs):
        self.calls += 1
        if not self.replies:
            raise AssertionError("model called more times than the script provides")
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


class StubMemory:
    def __init__(self):
        self.recalled = []

    def recall(self, text, limit=None):
        self.recalled.append(text)
        return []

    def fingerprint_history(self, fp):
        return {"total_seen": 12, "times_alerted": 1, "times_suppressed": 0}


def registry_with(tool_name, result, calls_log):
    reg = ToolRegistry()
    reg.register(
        Tool(
            name=tool_name,
            description="stub",
            parameters={"q": "anything"},
            required=(),
            fn=lambda **kw: (calls_log.append(kw), result)[1],
        )
    )
    return reg


def build(cfg, replies, tool_name="probe", tool_result=None, calls_log=None):
    registry = registry_with(
        tool_name,
        tool_result or {"rows": []},
        calls_log if calls_log is not None else [],
    )
    return TriageAgent(
        cfg, StubCortex(replies), StubMemory(), registry, SkillLibrary.load(cfg.skills_dir)
    )


def test_immediate_decision(cfg, group):
    agent = build(cfg, [{"thought": "clear cut", "decision": {
        "severity": "HIGH", "action": "ALERT", "title": "t", "summary": "s",
        "likely_cause": "c", "recommended_actions": ["do x"], "confidence": 0.8,
        "lessons_used": [],
    }}])
    result = agent.triage(group)
    assert result.iterations == 1
    assert result.decision["action"] == "ALERT"
    assert result.error is None


def test_tool_call_then_decision(cfg, group):
    calls = []
    agent = build(
        cfg,
        [
            {"thought": "need evidence", "tool": "probe", "args": {"q": "history"}},
            {"thought": "now I know", "decision": {"severity": "LOW", "action": "WATCH"}},
        ],
        tool_result={"rows": [{"n": 3}]},
        calls_log=calls,
    )
    result = agent.triage(group)

    assert result.iterations == 2
    assert calls == [{"q": "history"}], "the tool should have been dispatched with its args"
    kinds = [entry["kind"] for entry in result.trace]
    assert kinds == ["BRIEF", "TOOL_CALL", "TOOL_RESULT", "FINAL"]


def test_iteration_budget_exhaustion_never_alerts(cfg, group):
    """A model that loops forever must not be able to page anyone."""
    agent = build(cfg, [{"tool": "probe", "args": {}} for _ in range(cfg.max_iterations)])
    result = agent.triage(group)

    assert result.iterations == cfg.max_iterations
    assert result.decision["action"] == "WATCH"
    assert result.decision["degraded"] is True
    assert result.error == "iteration budget exhausted"


def test_model_exception_degrades_to_watch(cfg, group):
    agent = build(cfg, [RuntimeError("cortex unavailable")])
    result = agent.triage(group)

    assert result.decision["action"] == "WATCH"
    assert "cortex unavailable" in result.error


def test_unknown_tool_is_reported_back_not_fatal(cfg, group):
    agent = build(
        cfg,
        [
            {"tool": "does_not_exist", "args": {}},
            {"decision": {"severity": "MEDIUM", "action": "WATCH"}},
        ],
    )
    result = agent.triage(group)

    assert result.iterations == 2
    observation = result.trace[2]["payload"]["result"]
    assert "unknown tool" in observation["error"]


def test_malformed_reply_gets_one_nudge(cfg, group):
    """Neither tool nor decision: correct the model rather than burning the budget."""
    agent = build(
        cfg,
        [
            {"thought": "hmm"},
            {"decision": {"severity": "LOW", "action": "WATCH"}},
        ],
    )
    result = agent.triage(group)
    assert result.iterations == 2
    assert result.decision["action"] == "WATCH"


def test_brief_includes_history_and_signal(cfg, group):
    agent = build(cfg, [{"decision": {"severity": "LOW", "action": "WATCH"}}])
    brief = agent.triage(group).trace[0]["payload"]

    assert brief["signal"]["fingerprint"] == "fp-1"
    assert brief["signal"]["occurrences"] == 4
    assert brief["signature_history"]["total_seen"] == 12
