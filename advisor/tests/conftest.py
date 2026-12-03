"""Fixtures for the advisor's suite.

Its own, not the agent's: these tests build an `AdvisorConfig` and never touch
`snow_gent`. The only thing shared is the database stand-in from `snow_core`.
"""

from __future__ import annotations

import dataclasses
import os

import pytest

from snow_advisor.config import AdvisorConfig
from snow_core.testing import FakeDb


@pytest.fixture
def make_config(monkeypatch):
    """Return a factory producing an AdvisorConfig with test-safe defaults."""

    def _make(**overrides) -> AdvisorConfig:
        for key in list(os.environ):
            if key.startswith("SNOW_ADVISOR_"):
                monkeypatch.delenv(key, raising=False)
        return dataclasses.replace(AdvisorConfig.from_env(), **overrides)

    return _make


@pytest.fixture
def fake_db():
    return FakeDb
