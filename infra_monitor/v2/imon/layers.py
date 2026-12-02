"""Classify DATABASE.SCHEMA names with the configured layer rules, offline.

This mirrors what V_OBJECT_INVENTORY does in SQL (first match by priority,
full-match regex against the uppercased name), so layer rules can be fitted to
an account's real schemas before anything is applied. The configure skill feeds
it `SHOW SCHEMAS IN ACCOUNT` and proposes rules for whatever lands in
9-UNCLASSIFIED, instead of guessing from a generic list.

Snowflake's RLIKE is POSIX-flavoured and Python's `re` is not, but the subset
the rules use (anchors, classes, alternation, groups) behaves the same in both.
"""

from __future__ import annotations

import json
import re
from collections import Counter

from .config import UNCLASSIFIED, LayerRule

_DB_KEYS = ("database_name", "catalog_name")
_SCHEMA_KEYS = ("name", "schema_name")


def classify(name: str, rules: list[LayerRule]) -> str:
    upper = name.upper()
    for rule in sorted(rules, key=lambda r: r.priority):
        if re.fullmatch(rule.pattern, upper):
            return rule.layer
    return UNCLASSIFIED


def read_names(text: str) -> list[str]:
    """DATABASE.SCHEMA names from plain lines, or from `snow sql --format json`
    output of SHOW SCHEMAS / INFORMATION_SCHEMA.SCHEMATA."""
    stripped = text.strip()
    if not stripped:
        return []
    if stripped[0] in "[{":
        data = json.loads(stripped)
        rows = data if isinstance(data, list) else [data]
        if rows and isinstance(rows[0], list):  # one list per statement
            rows = [r for group in rows for r in group]
        names = []
        for row in rows:
            lower = {str(k).lower(): v for k, v in row.items()}
            db = next((lower[k] for k in _DB_KEYS if k in lower), None)
            schema = next((lower[k] for k in _SCHEMA_KEYS if k in lower), None)
            if db and schema:
                names.append(f"{db}.{schema}")
        return names
    return [line.strip() for line in stripped.splitlines() if line.strip()]


def report(names: list[str], rules: list[LayerRule], show: int = 50) -> str:
    layers = {n: classify(n, rules) for n in names}
    counts = Counter(layers.values())
    lines = [f"{len(names)} schemas"]
    for layer in sorted(counts):
        lines.append(f"  {layer:<16} {counts[layer]:>5}")
    unclassified = sorted(n for n, layer in layers.items() if layer == UNCLASSIFIED)
    if unclassified:
        lines += ["", f"{UNCLASSIFIED} ({len(unclassified)}) — these need a rule:"]
        lines += [f"  {n}" for n in unclassified[:show]]
        if len(unclassified) > show:
            lines.append(f"  ... and {len(unclassified) - show} more")
    return "\n".join(lines)
