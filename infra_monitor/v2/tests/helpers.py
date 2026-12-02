"""Shared fixtures-as-functions for the imon tests. No Snowflake connection anywhere."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from imon.build import ROOT, Paths


def default_raw() -> dict[str, Any]:
    return yaml.safe_load((ROOT / "monitor.yml").read_text(encoding="utf-8"))


def paths_for(tmp_path: Path, raw: dict[str, Any] | None = None,
              catalog: Path | None = None) -> Paths:
    """A config in tmp_path (default: the shipped monitor.yml), the real catalog
    and templates unless given, and output under tmp_path."""
    cfg = tmp_path / "monitor.yml"
    cfg.write_text(yaml.safe_dump(raw if raw is not None else default_raw()), encoding="utf-8")
    return Paths(cfg, catalog or ROOT / "catalog", ROOT / "sql", tmp_path / "build")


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
