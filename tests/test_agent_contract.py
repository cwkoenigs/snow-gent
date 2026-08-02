"""The harness must survive anything the model returns.

`_normalise_decision` is the boundary between model output and real-world
effects. Every test here is a case that would otherwise cause an unintended page
or a crash.
"""

from datetime import UTC, datetime

import pytest

from snow_gent.agent import _fallback_decision, _normalise_decision
from snow_gent.collect import SignalGroup
from snow_gent.config import severity_at_least
from snow_gent.cortex import extract_json
from snow_gent.memory import Lesson


@pytest.fixture
def group():
    now = datetime(2026, 8, 1, 12, 0, tzinfo=UTC)
    return SignalGroup(
        fingerprint="abc123",
        source="query_history",
        scope="003001|WH",
        sample_message="Insufficient privileges to operate on table 'EVENTS'",
        occurrences=7,
        first_seen=now,
        last_seen=now,
    )


@pytest.fixture
def lessons():
    return [
        Lesson("L-1", "ESCALATE", "auth failures", "escalate", "", 0.8, 4, 0),
        Lesson("L-2", "CONTEXT", "timeouts", "check history", "", 0.5, 1, 1),
    ]


def test_valid_decision_passes_through(group, lessons):
    out = _normalise_decision(
        {
            "severity": "HIGH",
            "action": "ALERT",
            "title": "Grant revoked on EVENTS",
            "summary": "Ingestion is failing.",
            "likely_cause": "A REVOKE at 11:50.",
            "recommended_actions": ["Check grants"],
            "confidence": 0.9,
            "lessons_used": ["L-1"],
        },
        group,
        lessons,
    )
    assert out["severity"] == "HIGH"
    assert out["action"] == "ALERT"
    assert out["lessons_used"] == ["L-1"]
    assert out["confidence"] == 0.9


def test_unknown_severity_falls_back_to_medium(group, lessons):
    out = _normalise_decision({"severity": "APOCALYPTIC", "action": "ALERT"}, group, lessons)
    assert out["severity"] == "MEDIUM"


def test_unknown_action_falls_back_to_watch(group, lessons):
    """An unrecognised action must never become ALERT."""
    out = _normalise_decision({"severity": "HIGH", "action": "PAGE_EVERYONE"}, group, lessons)
    assert out["action"] == "WATCH"


def test_hallucinated_lesson_ids_are_dropped(group, lessons):
    """A model claiming credit for lessons it was never shown would corrupt scoring."""
    out = _normalise_decision(
        {"severity": "LOW", "action": "WATCH", "lessons_used": ["L-1", "L-999", "made-up"]},
        group,
        lessons,
    )
    assert out["lessons_used"] == ["L-1"]


def test_confidence_is_clamped(group, lessons):
    assert _normalise_decision({"confidence": 5.0}, group, lessons)["confidence"] == 1.0
    assert _normalise_decision({"confidence": -3}, group, lessons)["confidence"] == 0.0
    assert _normalise_decision({"confidence": "nope"}, group, lessons)["confidence"] == 0.5


def test_string_recommended_actions_are_wrapped(group, lessons):
    out = _normalise_decision({"recommended_actions": "do the thing"}, group, lessons)
    assert out["recommended_actions"] == ["do the thing"]


def test_non_dict_decision_degrades_safely(group, lessons):
    out = _normalise_decision("I think it's fine", group, lessons)
    assert out["action"] == "WATCH"
    assert out["degraded"] is True


def test_suppress_hours_are_coerced(group, lessons):
    assert _normalise_decision({"suppress_hours": "24"}, group, lessons)["suppress_hours"] == 24
    assert _normalise_decision({"suppress_hours": 0}, group, lessons)["suppress_hours"] == 1
    assert _normalise_decision({"suppress_hours": "soon"}, group, lessons)["suppress_hours"] is None


def test_fallback_never_alerts(group):
    """A failing agent must not page about its own failure."""
    assert _fallback_decision(group, "model timeout")["action"] == "WATCH"


# -- severity floor ---------------------------------------------------------


def test_severity_ordering():
    assert severity_at_least("CRITICAL", "HIGH")
    assert severity_at_least("HIGH", "HIGH")
    assert not severity_at_least("MEDIUM", "HIGH")
    assert not severity_at_least("NOISE", "LOW")


def test_unknown_severity_is_below_any_floor():
    """Garbage severity must fail closed, not open."""
    assert not severity_at_least("WHATEVER", "LOW")


# -- JSON extraction --------------------------------------------------------


def test_extract_plain_json():
    assert extract_json('{"a": 1}') == {"a": 1}


def test_extract_from_markdown_fence():
    assert extract_json('```json\n{"a": 1}\n```') == {"a": 1}


def test_extract_with_preamble_and_trailer():
    text = 'Here is my decision:\n{"action": "WATCH"}\nLet me know if you need more.'
    assert extract_json(text) == {"action": "WATCH"}


def test_extract_handles_braces_inside_strings():
    text = 'prose {"msg": "a } brace in a string", "ok": true} trailing'
    assert extract_json(text)["ok"] is True


def test_extract_handles_nested_objects():
    assert extract_json('{"decision": {"severity": "HIGH"}}')["decision"]["severity"] == "HIGH"


def test_extract_raises_on_no_json():
    with pytest.raises(ValueError):
        extract_json("I could not decide.")
