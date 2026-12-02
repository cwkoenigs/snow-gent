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


def test_lookback_shorter_than_the_interval_is_refused(monkeypatch):
    """Errors between cycles would never be read, and nothing would say so."""
    _env(monkeypatch, SNOW_GENT_LOOKBACK_MINUTES="5", SNOW_GENT_POLL_INTERVAL_SECONDS="900")
    with pytest.raises(ConfigError, match="shorter than"):
        Config.from_env()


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


@pytest.mark.parametrize("key", ["SNOW_GENT_MAX_ITERATIONS", "SNOW_GENT_MAX_GROUPS_PER_RUN"])
def test_zero_budgets_are_refused(monkeypatch, key):
    """Zero does not fail loudly; the model is simply never called."""
    _env(monkeypatch, **{key: "0"})
    with pytest.raises(ConfigError, match="at least 1"):
        Config.from_env()
