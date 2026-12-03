"""Test doubles shared by every piece's suite.

Tests in this repo must not need a Snowflake connection. This is the stand-in
they use instead: it records statements rather than running them, which is
also what lets a test assert on exactly which tables a piece writes to.
"""

from __future__ import annotations

from typing import Any


class FakeDb:
    """A `Db` stand-in that records statements instead of executing them.

    `query_results` is a queue: each `query` call returns the next entry, or
    an empty list once it runs out.
    """

    def __init__(self, query_results: list | None = None) -> None:
        self.executed: list[tuple[str, dict]] = []
        self.queries: list[tuple[str, dict]] = []
        self.query_results = query_results or []

    def query(self, sql: str, params: Any = None) -> list[dict]:
        self.queries.append((sql, params or {}))
        return self.query_results.pop(0) if self.query_results else []

    def execute(self, sql: str, params: Any = None) -> None:
        self.executed.append((sql, params or {}))

    def executemany(self, sql: str, rows: Any) -> None:
        self.executed.extend((sql, row) for row in rows)

    def scalar(self, sql: str, params: Any = None) -> Any:
        return None

    def close(self) -> None:
        pass


def unescape_sql_literal(literal: str) -> str:
    """Read a Snowflake single-quoted literal back the way Snowflake does."""
    assert literal[0] == literal[-1] == "'"
    out, i, body = [], 0, literal[1:-1]
    while i < len(body):
        ch = body[i]
        if ch == "\\":
            out.append(body[i + 1])
            i += 2
        elif ch == "'":
            assert body[i + 1] == "'", "unescaped quote inside literal"
            out.append("'")
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)
