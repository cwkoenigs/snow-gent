"""Harness enforcement — the boundary between a model's opinion and reality.

Every test here corresponds to a way the model can be wrong, adversarially or
by accident. An adversarial audit found that SUPPRESS originally bypassed all
of it: the model could mute a signature indefinitely, at any severity, at any
confidence, and a suppressed fingerprint short-circuits before inference and so
is never reconsidered. These tests exist so that cannot come back.
"""

from datetime import UTC, datetime

import pytest

from snow_gent.collect import SignalGroup
from snow_gent.runner import Runner


@pytest.fixture
def group():
    now = datetime(2026, 8, 1, 2, 15, tzinfo=UTC)
    return SignalGroup(
        fingerprint="fp-1", source="task_history", scope="D.S.LOAD_ORDERS",
        sample_message="Task LOAD_ORDERS failed", occurrences=4,
        first_seen=now, last_seen=now,
    )


@pytest.fixture
def runner(make_config, fake_db):
    return Runner(fake_db(), make_config())


def decide(**kw):
    base = {
        "severity": "LOW", "action": "WATCH", "title": "t", "summary": "s",
        "likely_cause": "c", "recommended_actions": [], "confidence": 0.9,
        "lessons_used": [], "suppress_hours": None, "degraded": False,
    }
    base.update(kw)
    return base


# -- the ALERT path ---------------------------------------------------------


def test_alert_passes_when_everything_is_clean(runner, group):
    outcome, _ = runner._enforce(group, decide(severity="HIGH", action="ALERT"), 0, {})
    assert outcome == "ALERTED"


def test_alert_below_the_severity_floor_is_downgraded(runner, group):
    outcome, reason = runner._enforce(group, decide(severity="MEDIUM", action="ALERT"), 0, {})
    assert outcome == "WATCHED"
    assert "below the HIGH alert floor" in reason


def test_per_run_alert_cap_is_enforced(runner, group):
    cap = runner.cfg.max_alerts_per_run
    outcome, reason = runner._enforce(group, decide(severity="CRITICAL", action="ALERT"), cap, {})
    assert outcome == "WATCHED"
    assert "cap" in reason


# -- the SUPPRESS path: silencing is privileged ------------------------------


def test_suppress_is_allowed_for_a_confident_low_severity_novel_signature(runner, group):
    outcome, _ = runner._enforce(
        group, decide(severity="NOISE", action="SUPPRESS", confidence=0.9), 0, {}
    )
    assert outcome == "SUPPRESSED"


def test_cannot_suppress_something_it_just_called_serious(runner, group):
    """A HIGH-severity SUPPRESS is a self-contradictory decision, not a licence."""
    outcome, reason = runner._enforce(
        group, decide(severity="HIGH", action="SUPPRESS", confidence=0.99), 0, {}
    )
    assert outcome == "WATCHED"
    assert "refused to suppress" in reason


def test_cannot_suppress_on_low_confidence(runner, group):
    outcome, reason = runner._enforce(
        group, decide(severity="LOW", action="SUPPRESS", confidence=0.3), 0, {}
    )
    assert outcome == "WATCHED"
    assert "below the" in reason and "floor for suppression" in reason


def test_cannot_suppress_a_signature_that_has_paged_before(runner, group):
    """Once a human has seen it, only a human may call it noise."""
    outcome, reason = runner._enforce(
        group,
        decide(severity="LOW", action="SUPPRESS", confidence=0.95),
        0,
        {"times_alerted": 2},
    )
    assert outcome == "WATCHED"
    assert "human NOISE verdict" in reason


def test_degraded_decision_cannot_suppress(runner, group):
    """The fallback decision is WATCH; a failed triage must never mute anything."""
    from snow_gent.agent import _fallback_decision

    fallback = _fallback_decision(group, "model timeout")
    outcome, _ = runner._enforce(group, fallback, 0, {})
    assert outcome == "WATCHED"


def test_nan_confidence_cannot_suppress(runner, group):
    """Belt and braces with `_normalise_decision`: the gate itself must hold
    even if a NaN reaches it, because `nan < floor` is False."""
    outcome, reason = runner._enforce(
        group, decide(severity="NOISE", action="SUPPRESS", confidence=float("nan")), 0, {}
    )
    assert outcome == "WATCHED"
    assert "floor for suppression" in reason


def test_cannot_suppress_when_history_is_unavailable(runner, group):
    """`{}` means "never paged" and permits a mute. A failed lookup is marked
    so it cannot be read that way."""
    outcome, reason = runner._enforce(
        group,
        decide(severity="NOISE", action="SUPPRESS", confidence=0.99),
        0,
        {"unavailable": True},
    )
    assert outcome == "WATCHED"
    assert "refusing to suppress blind" in reason


# -- suppression duration ---------------------------------------------------


def test_model_authored_suppression_is_always_time_boxed(runner, group, monkeypatch):
    """suppress_hours=None means indefinite in the schema. The model must not
    be able to write one — an indefinite mute is invisible and permanent."""
    written = {}
    monkeypatch.setattr(
        runner.memory, "suppress",
        lambda fp, reason, hours: written.update(fp=fp, reason=reason, hours=hours),
    )
    monkeypatch.setattr(runner.memory, "record_episode", lambda **kw: "E-x")
    monkeypatch.setattr(runner.memory, "record_outcome", lambda *a: None)
    monkeypatch.setattr(runner.memory, "upsert_fingerprint", lambda *a: None)
    monkeypatch.setattr(runner.memory, "is_suppressed", lambda fp: None)
    monkeypatch.setattr(runner.memory, "fingerprint_history", lambda fp: {})

    class Result:
        decision = decide(
            severity="NOISE", action="SUPPRESS", confidence=0.95, suppress_hours=None
        )
        trace = []
        iterations = 1

    monkeypatch.setattr(runner.agent, "triage", lambda g: Result())
    monkeypatch.setattr(runner, "_write_trace", lambda *a: None)

    runner._handle_group("R-1", group, 0)

    assert written["hours"] is not None, "an indefinite mute was written"
    assert written["hours"] == runner.cfg.max_suppress_hours


def test_suppression_duration_is_clamped_to_the_maximum(runner, group, monkeypatch):
    written = {}
    monkeypatch.setattr(
        runner.memory, "suppress",
        lambda fp, reason, hours: written.update(hours=hours),
    )
    for name in ("record_episode", "record_outcome", "upsert_fingerprint"):
        monkeypatch.setattr(runner.memory, name, lambda *a, **kw: "E-x")
    monkeypatch.setattr(runner.memory, "is_suppressed", lambda fp: None)
    monkeypatch.setattr(runner.memory, "fingerprint_history", lambda fp: {})

    class Result:
        decision = decide(
            severity="NOISE", action="SUPPRESS", confidence=0.95, suppress_hours=100_000
        )
        trace = []
        iterations = 1

    monkeypatch.setattr(runner.agent, "triage", lambda g: Result())
    monkeypatch.setattr(runner, "_write_trace", lambda *a: None)

    runner._handle_group("R-1", group, 0)
    assert written["hours"] == runner.cfg.max_suppress_hours
