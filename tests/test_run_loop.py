"""The cycle as a whole: containment, budgeting, ordering, and coverage.

`test_enforce.py` pins what happens to one decision. These tests pin what
happens to a *cycle* — the properties that only show up across groups, and the
ones that decide whether an error is looked at at all.
"""

from datetime import UTC, datetime, timedelta

import pytest

from snow_gent import runner as runner_module
from snow_gent.collect import MAX_CATCH_UP, SignalGroup, catch_up_window
from snow_gent.runner import MAX_CONSECUTIVE_GROUP_FAILURES, Runner

NOW = datetime(2026, 8, 1, 12, 0, tzinfo=UTC)


def make_group(name: str, occurrences: int = 1) -> SignalGroup:
    return SignalGroup(
        fingerprint=name, source="event_table", scope="svc",
        sample_message=f"error from {name}", occurrences=occurrences,
        first_seen=NOW, last_seen=NOW,
    )


def decision(**kw):
    base = {
        "severity": "LOW", "action": "WATCH", "title": "t", "summary": "s",
        "likely_cause": "c", "recommended_actions": [], "confidence": 0.9,
        "lessons_used": [], "suppress_hours": None, "degraded": False,
    }
    base.update(kw)
    return base


class Result:
    def __init__(self, **kw):
        self.decision = decision(**kw)
        self.trace = []
        self.iterations = 1


@pytest.fixture
def harness(make_config, fake_db, monkeypatch):
    """A Runner whose collaborators are scripted and whose calls are logged."""

    def build(groups, *, suppressed=(), triage=None, **cfg_overrides):
        runner = Runner(fake_db(), make_config(**cfg_overrides))
        calls: list[tuple[str, str]] = []
        monkeypatch.setattr(runner_module, "collect", lambda *a, **kw: list(groups))

        def log_call(name, value=None):
            def fn(fp, *a, **kw):
                calls.append((name, fp))
                return value
            return fn

        monkeypatch.setattr(runner.memory, "upsert_fingerprint", log_call("upsert"))
        monkeypatch.setattr(runner.memory, "record_outcome", log_call("outcome"))
        monkeypatch.setattr(runner.memory, "fingerprint_history", log_call("history"))
        monkeypatch.setattr(runner.memory, "recently_alerted", lambda fp: None)
        monkeypatch.setattr(
            runner.memory, "is_suppressed",
            lambda fp: {"REASON": "muted by a human"} if fp in suppressed else None,
        )
        monkeypatch.setattr(runner.memory, "record_episode", lambda **kw: f"E-{kw['fingerprint']}")
        monkeypatch.setattr(runner, "_write_trace", lambda *a: None)

        def default_triage(group):
            calls.append(("triage", group.fingerprint))
            return Result()

        monkeypatch.setattr(runner.agent, "triage", triage or default_triage)
        return runner, calls

    return build


# -- containment --------------------------------------------------------------


def test_one_failing_group_does_not_blind_the_rest(harness):
    """A record that breaks triage must cost that record, not the cycle."""
    groups = [make_group("a"), make_group("poison"), make_group("c")]

    def triage(group):
        if group.fingerprint == "poison":
            raise ValueError("malformed evidence")
        return Result()

    runner, _ = harness(groups, triage=triage)
    summary = runner.run_once(NOW)

    assert "error" not in summary, "an isolated failure must not fail the run"
    assert summary["groups_considered"] == 3
    assert summary["groups_failed"] == 1
    assert summary["watched"] == 2
    assert [e["outcome"] for e in summary["episodes"]] == ["WATCHED", "FAILED", "WATCHED"]


def test_isolated_failures_are_recorded_on_the_run(harness):
    """OK with a note — not silently OK."""
    runner, _ = harness(
        [make_group("a"), make_group("poison")],
        triage=lambda g: (_ for _ in ()).throw(ValueError("boom"))
        if g.fingerprint == "poison" else Result(),
    )
    runner.run_once(NOW)

    finish_sql, params = runner.db.executed[-1]
    assert "UPDATE" in finish_sql and "AGENT_RUNS" in finish_sql
    assert params["status"] == "OK"
    assert "1 group(s) failed" in params["error"] and "poison" in params["error"]


def test_consecutive_failures_abort_the_cycle(harness):
    """Every group failing the same way is a dead connection, not bad data."""
    groups = [make_group(f"g{i}") for i in range(10)]
    attempts = []

    def triage(group):
        attempts.append(group.fingerprint)
        raise ConnectionError("connection reset")

    runner, _ = harness(groups, triage=triage)
    summary = runner.run_once(NOW)

    assert "error" in summary
    assert len(attempts) == MAX_CONSECUTIVE_GROUP_FAILURES, "kept hammering a dead connection"
    assert runner.db.executed[-1][1]["status"] == "FAILED"


# -- the triage budget --------------------------------------------------------


def test_suppressed_groups_do_not_spend_the_triage_budget(harness):
    """Muted signatures are usually the loudest, so they rank first. If they
    counted against the cap, already-silenced noise would crowd out the one new
    failure the agent exists to catch."""
    loud_and_muted = [make_group(f"muted{i}", occurrences=1000 - i) for i in range(5)]
    quiet_and_new = [make_group("new1"), make_group("new2")]

    runner, calls = harness(
        loud_and_muted + quiet_and_new,
        suppressed={g.fingerprint for g in loud_and_muted},
        max_groups_per_run=2,
    )
    summary = runner.run_once(NOW)

    triaged = [fp for name, fp in calls if name == "triage"]
    assert triaged == ["new1", "new2"]
    assert summary["suppressed"] == 5
    assert summary["groups_deferred"] == 0


def test_triage_cap_still_bounds_inference(harness):
    groups = [make_group(f"g{i}") for i in range(6)]
    runner, calls = harness(groups, max_groups_per_run=4)
    summary = runner.run_once(NOW)

    assert len([c for c in calls if c[0] == "triage"]) == 4
    assert summary["groups_deferred"] == 2


# -- novelty ------------------------------------------------------------------


def test_history_is_read_before_this_window_is_counted(harness):
    """Counting first gave every signature a FINGERPRINT_STATS row before the
    agent looked, so "never seen before" could not be observed."""
    runner, calls = harness([make_group("fresh")])
    runner.run_once(NOW)

    names = [name for name, fp in calls if fp == "fresh"]
    assert names.index("triage") < names.index("upsert")
    assert names.index("history") < names.index("upsert")


def test_suppressed_signatures_are_still_counted(harness):
    runner, calls = harness([make_group("muted")], suppressed={"muted"})
    runner.run_once(NOW)
    assert ("upsert", "muted") in calls
    assert ("triage", "muted") not in calls


def test_unreadable_history_blocks_suppression(harness, monkeypatch):
    """An empty history reads as "never paged", which permits a mute. A lookup
    that failed must not be mistaken for one that came back empty."""
    written = []
    runner, _ = harness(
        [make_group("fp")],
        triage=lambda g: Result(severity="NOISE", action="SUPPRESS", confidence=0.99),
    )
    monkeypatch.setattr(
        runner.memory, "fingerprint_history",
        lambda fp: (_ for _ in ()).throw(RuntimeError("lookup failed")),
    )
    monkeypatch.setattr(runner.memory, "suppress", lambda *a, **kw: written.append(a))

    summary = runner.run_once(NOW)

    assert summary["episodes"][0]["outcome"] == "WATCHED"
    assert not written, "a mute was written without knowing the signature's history"


# -- window coverage ----------------------------------------------------------


def test_window_is_the_plain_lookback_when_cycles_are_on_time(make_config):
    cfg = make_config(lookback_minutes=15)
    start, end = catch_up_window(cfg, NOW, seconds_since_last_ok=300)
    assert (start, end) == (NOW - timedelta(minutes=15), NOW)


def test_window_is_the_plain_lookback_on_first_ever_run(make_config):
    cfg = make_config(lookback_minutes=15)
    assert catch_up_window(cfg, NOW, None)[0] == NOW - timedelta(minutes=15)


def test_window_widens_to_cover_a_gap(make_config):
    """A cycle that overran, or a restart after downtime, must not leave an
    unread stretch behind it."""
    cfg = make_config(lookback_minutes=15)
    start, _ = catch_up_window(cfg, NOW, seconds_since_last_ok=45 * 60)
    assert start == NOW - timedelta(minutes=45)


def test_catch_up_is_bounded(make_config):
    cfg = make_config(lookback_minutes=15)
    start, _ = catch_up_window(cfg, NOW, seconds_since_last_ok=14 * 24 * 3600)
    assert start == NOW - MAX_CATCH_UP


def test_runner_widens_its_window_from_the_last_ok_run(harness, monkeypatch):
    runner, _ = harness([])
    monkeypatch.setattr(runner.db, "scalar", lambda sql, params=None: 3600)
    summary = runner.run_once(NOW)
    assert summary["window_start"] == (NOW - timedelta(hours=1)).isoformat()


def test_watermark_failure_falls_back_to_the_lookback(harness, monkeypatch):
    """Reading the watermark is an optimisation. It must never stop a cycle."""
    runner, _ = harness([], lookback_minutes=15)

    def broken(sql, params=None):
        raise RuntimeError("AGENT_RUNS unreadable")

    monkeypatch.setattr(runner.db, "scalar", broken)
    summary = runner.run_once(NOW)
    assert "error" not in summary
    assert summary["window_start"] == (NOW - timedelta(minutes=15)).isoformat()
