"""Configuration that would silently disable something must refuse to load.

`Config.from_env` is the last point at which a bad setting is cheap. Past it,
each of these runs without error and quietly does less than it appears to.
"""

import os

import pytest

from snow_gent.config import Config, ConfigError


def _env(monkeypatch, **values):
    for key in list(os.environ):
        if key.startswith("SNOW_GENT_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("SNOW_GENT_EVENT_TABLE", "D.T.EVENTS")
    monkeypatch.setenv("SNOW_GENT_DRY_RUN", "true")
    for key, value in values.items():
        monkeypatch.setenv(key, value)


def test_a_short_lookback_is_widened_not_fatal(monkeypatch, caplog):
    """Errors between cycles would never be read. But refusing to start is the
    wrong cure for a monitor: a config an older version accepted would
    crash-loop after an upgrade, and total blindness is worse than a gap. The
    agent widens the lookback to cover the interval, says so, and runs."""
    _env(monkeypatch, SNOW_GENT_LOOKBACK_MINUTES="5", SNOW_GENT_POLL_INTERVAL_SECONDS="900")
    with caplog.at_level("WARNING"):
        cfg = Config.from_env()
    assert cfg.lookback_minutes == 15
    assert cfg.lookback_minutes * 60 >= cfg.poll_interval_seconds
    assert "SNOW_GENT_LOOKBACK_MINUTES" in caplog.text


def test_the_widened_lookback_rounds_up(monkeypatch):
    """A 100s interval needs 2 minutes, not 1."""
    _env(monkeypatch, SNOW_GENT_LOOKBACK_MINUTES="1", SNOW_GENT_POLL_INTERVAL_SECONDS="100")
    assert Config.from_env().lookback_minutes == 2


def test_lookback_equal_to_the_interval_is_accepted(monkeypatch):
    _env(monkeypatch, SNOW_GENT_LOOKBACK_MINUTES="5", SNOW_GENT_POLL_INTERVAL_SECONDS="300")
    assert Config.from_env().lookback_minutes == 5


@pytest.mark.parametrize("bad", ["nan", "inf", "seventy percent"])
def test_non_finite_thresholds_are_refused(monkeypatch, bad):
    """A NaN floor makes `confidence >= floor` False for everything — or, in
    the other form, True for everything. Either way the guardrail is gone."""
    _env(monkeypatch, SNOW_GENT_MIN_CONFIDENCE_TO_SUPPRESS=bad)
    with pytest.raises(ConfigError):
        Config.from_env()


@pytest.mark.parametrize(
    "key, default",
    [("SNOW_GENT_MAX_ITERATIONS", 12), ("SNOW_GENT_MAX_GROUPS_PER_RUN", 25)],
)
def test_zero_budgets_fall_back_to_the_default(monkeypatch, caplog, key, default):
    """Zero does not fail loudly on its own; the model is simply never called.
    The agent starts with the default and logs why."""
    _env(monkeypatch, **{key: "0"})
    with caplog.at_level("WARNING"):
        cfg = Config.from_env()
    assert getattr(cfg, key.removeprefix("SNOW_GENT_").lower()) == default
    assert key in caplog.text


def test_a_bad_advisor_setting_cannot_stop_the_alerting_loop(monkeypatch, caplog):
    """The advisor and the agent share a Config and nothing else. A typo in
    one must not take the other down."""
    _env(
        monkeypatch,
        SNOW_GENT_ADVISOR_MAX_SIZE="Enormous",
        SNOW_GENT_ADVISOR_TIME_VALUE="-1",
    )
    with caplog.at_level("WARNING"):
        cfg = Config.from_env()
    assert cfg.advisor_max_size == "2X-Large"
    assert cfg.advisor_time_value == 1.0
    assert "ADVISOR_MAX_SIZE" in caplog.text and "ADVISOR_TIME_VALUE" in caplog.text
