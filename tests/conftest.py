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


class FakeDb:
    """A Db stand-in that records statements instead of executing them.

    Enough to construct a Runner and exercise the guardrail logic, which is
    pure decision-making and touches the database only through Memory.
    """

    def __init__(self, query_results: list | None = None) -> None:
        self.executed: list[tuple[str, dict]] = []
        self.queries: list[tuple[str, dict]] = []
        self.query_results = query_results or []

    def query(self, sql, params=None):
        self.queries.append((sql, params or {}))
        return self.query_results.pop(0) if self.query_results else []

    def execute(self, sql, params=None):
        self.executed.append((sql, params or {}))

    def executemany(self, sql, rows):
        self.executed.extend((sql, row) for row in rows)

    def scalar(self, sql, params=None):
        return None

    def close(self):
        pass


@pytest.fixture
def fake_db():
    return FakeDb
