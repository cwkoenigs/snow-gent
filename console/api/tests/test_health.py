"""Health derivation is the console's only real logic, so it is the only thing
worth pinning. Everything else is a SELECT and a React component.

No Snowflake connection here, matching the agent's own test convention.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from snow_gent_console.app import _derive_health

INTERVAL = 300


def _run(*, minutes_ago: float, status: str = "OK", duration_ms: int = 5_000) -> dict:
    started = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=minutes_ago)
    return {"started_at": started, "status": status, "duration_ms": duration_ms}


def test_no_runs_is_unknown_not_ok():
    """An empty window must never read as healthy — that is the failure mode
    where a dead agent looks fine because it stopped writing rows."""
    health = _derive_health([], INTERVAL)
    assert health["state"] == "unknown"
    assert health["consecutive_failures"] == 0


def test_recent_successful_runs_are_ok():
    runs = [_run(minutes_ago=15), _run(minutes_ago=10), _run(minutes_ago=1)]
    health = _derive_health(runs, INTERVAL)
    assert health["state"] == "ok"
    assert health["consecutive_failures"] == 0
    assert health["seconds_since_last_run"] == pytest.approx(60, abs=5)


def test_three_consecutive_failures_is_degraded():
    runs = [
        _run(minutes_ago=20),
        _run(minutes_ago=15, status="FAILED"),
        _run(minutes_ago=10, status="FAILED"),
        _run(minutes_ago=2, status="FAILED"),
    ]
    health = _derive_health(runs, INTERVAL)
    assert health["state"] == "degraded"
    assert health["consecutive_failures"] == 3


def test_consecutive_count_stops_at_the_last_success():
    """A failure older than the most recent success must not keep counting."""
    runs = [
        _run(minutes_ago=20, status="FAILED"),
        _run(minutes_ago=15, status="FAILED"),
        _run(minutes_ago=10),
        _run(minutes_ago=2, status="FAILED"),
    ]
    health = _derive_health(runs, INTERVAL)
    assert health["state"] == "warning"
    assert health["consecutive_failures"] == 1


def test_silence_longer_than_three_intervals_is_stalled():
    runs = [_run(minutes_ago=60)]
    health = _derive_health(runs, INTERVAL)
    assert health["state"] == "stalled"


def test_cycles_over_the_interval_budget_are_flagged():
    """server.py warns when a cycle outlasts its interval; surface the same fact
    rather than letting a slowly-drowning agent look healthy."""
    runs = [_run(minutes_ago=1, duration_ms=INTERVAL * 1000 + 1)]
    health = _derive_health(runs, INTERVAL)
    assert health["state"] == "warning"
    assert health["overruns"] == 1


# -- RUNNING rows: the runner writes one at the start of every cycle -----------


def test_a_cycle_in_flight_does_not_hide_a_failure_streak():
    """RUNNING is "no verdict yet", not "succeeded". Reading it as a success
    flipped a constantly-failing agent to healthy for the length of each cycle."""
    runs = [
        _run(minutes_ago=20, status="FAILED"),
        _run(minutes_ago=15, status="FAILED"),
        _run(minutes_ago=10, status="FAILED"),
        _run(minutes_ago=0.2, status="RUNNING", duration_ms=None),
    ]
    health = _derive_health(runs, INTERVAL)
    assert health["state"] == "degraded"
    assert health["consecutive_failures"] == 3


def test_a_healthy_agent_mid_cycle_is_still_ok():
    runs = [
        _run(minutes_ago=10),
        _run(minutes_ago=5),
        _run(minutes_ago=0.2, status="RUNNING", duration_ms=None),
    ]
    assert _derive_health(runs, INTERVAL)["state"] == "ok"


def test_a_cycle_that_never_finished_is_not_healthy():
    """An older RUNNING row means the process died mid-cycle. It was counted
    nowhere, so a killed-and-restarted agent read as clean."""
    runs = [
        _run(minutes_ago=20),
        _run(minutes_ago=15, status="RUNNING", duration_ms=None),
        _run(minutes_ago=10),
        _run(minutes_ago=1),
    ]
    health = _derive_health(runs, INTERVAL)
    assert health["state"] == "warning"
    assert "never finished" in health["reason"]


def test_an_abandoned_cycle_counts_toward_a_failure_streak():
    runs = [
        _run(minutes_ago=20, status="FAILED"),
        _run(minutes_ago=15, status="RUNNING", duration_ms=None),
        _run(minutes_ago=10, status="FAILED"),
        _run(minutes_ago=1, status="FAILED"),
    ]
    health = _derive_health(runs, INTERVAL)
    assert health["state"] == "degraded"
    assert health["consecutive_failures"] == 4


def test_only_an_unfinished_cycle_is_unknown_not_ok():
    """Same rule as the empty window: nothing has completed yet."""
    runs = [_run(minutes_ago=0.2, status="RUNNING", duration_ms=None)]
    assert _derive_health(runs, INTERVAL)["state"] == "unknown"


def test_a_cycle_running_past_its_interval_is_flagged():
    runs = [_run(minutes_ago=10), _run(minutes_ago=8, status="RUNNING", duration_ms=None)]
    health = _derive_health(runs, INTERVAL)
    assert health["state"] == "warning"
    assert health["overruns"] == 1
