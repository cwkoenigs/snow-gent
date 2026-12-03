"""Shared fixtures.

`make_config` builds a Config through `Config.from_env` rather than by listing
every field. Constructing the dataclass directly in each test meant that adding
a setting broke seven unrelated tests with a TypeError — the fixture is now
drift-proof by construction.
"""

from __future__ import annotations

import dataclasses
import os

import pytest

from snow_core.testing import FakeDb
from snow_gent.config import Config


@pytest.fixture
def make_config(tmp_path, monkeypatch):
    """Return a factory producing a Config with test-safe defaults."""

    def _make(**overrides) -> Config:
        # Isolate from whatever the developer has exported, and from
        # build/agent.env if a previous test loaded it.
        for key in list(os.environ):
            if key.startswith("SNOW_GENT_"):
                monkeypatch.delenv(key, raising=False)

        monkeypatch.setenv("SNOW_GENT_EVENT_TABLE", "D.T.EVENTS")
        monkeypatch.setenv("SNOW_GENT_DRY_RUN", "true")

        cfg = Config.from_env()
        return dataclasses.replace(cfg, skills_dir=tmp_path, **overrides)

    return _make


@pytest.fixture
def fake_db():
    return FakeDb
