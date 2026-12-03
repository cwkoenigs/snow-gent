"""Load monitor.yml, validate it, and derive the values templates actually use.

Validation runs on the raw file before anything renders. A bad value here would
otherwise surface as a Snowflake error in the middle of an apply, or — worse —
as SQL that runs fine and quietly matches nothing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from snow_core.templates import RenderError, Values, flatten, sql_literal

# Unquoted Snowflake identifiers, uppercase. `$` is legal in Snowflake but is
# refused here: the monitor's database name is embedded in a regex (the self
# rule), where `$` is an anchor.
IDENT = re.compile(r"^[A-Z_][A-Z0-9_]*$")
LAYER = re.compile(r"^[0-9]-[A-Z][A-Z0-9_]*$")
UNCLASSIFIED = "9-UNCLASSIFIED"
SELF_LAYER = "6-OPS"
SYSTEM_LAYER = "0-SYSTEM"  # hidden from the dashboard
# The dashboard gives each non-system layer one fixed colour from an 8-slot
# categorical palette. A ninth would have to reuse or invent a colour, and two
# layers that look alike defeat the chart.
MAX_LAYERS = 8

REQUIRED = (
    "monitor.database",
    "monitor.schema",
    "windows.cost_days",
    "windows.query_days",
    "windows.task_days",
    "windows.usage_days",
    "freshness.fresh_days",
    "freshness.recent_days",
    "freshness.aging_days",
    "security.admin_roles",
    "security.dormant_days",
    "layers.rules",
    "schedule.enabled",
    "schedule.warehouse",
    "schedule.cron",
    "dashboard.title",
)


@dataclass(frozen=True)
class LayerRule:
    priority: int
    pattern: str
    layer: str


@dataclass
class Config:
    values: Values
    raw_keys: set[str]
    rules: list[LayerRule]  # effective rules: configured + the self rule, by priority
    path: Path


def load(path: Path) -> Config:
    if not path.exists():
        raise RenderError(f"{path} not found")
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise RenderError(f"{path} is not valid YAML: {exc}") from exc
    if not isinstance(raw, dict):
        raise RenderError(f"{path} must contain a mapping at the top level")

    flat = flatten(raw)
    missing = [p for p in REQUIRED if flat.get(p) in (None, "", [])]
    if missing:
        raise RenderError(f"{path}: missing required value(s): {', '.join(missing)}")

    rules = _validate(flat, path)
    values = Values(flat)
    _derive(values, rules)
    return Config(values=values, raw_keys=set(flat), rules=rules, path=path)


# --------------------------------------------------------------------------
# Validation — reads the plain dict, so checking a key never counts as using it
# --------------------------------------------------------------------------


def _one_line(value: Any, where: str) -> str:
    text = str(value)
    if any(ord(ch) < 32 or ch in "  \x7f" for ch in text):
        raise RenderError(f"{where}: must be a single line without control characters")
    return text


def _ident(value: Any, where: str) -> str:
    text = _one_line(value, where)
    if not IDENT.match(text):
        raise RenderError(
            f"{where}: {text!r} is not an UPPERCASE unquoted identifier "
            "(letters, digits, underscore; not starting with a digit)"
        )
    return text


def _positive_int(value: Any, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise RenderError(f"{where}: must be a positive integer, got {value!r}")
    return value


def _validate(flat: dict[str, Any], path: Path) -> list[LayerRule]:
    where = str(path)
    database = _ident(flat["monitor.database"], f"{where}: monitor.database")
    _ident(flat["monitor.schema"], f"{where}: monitor.schema")

    for key in ("windows.cost_days", "windows.query_days", "windows.task_days",
                "windows.usage_days", "security.dormant_days"):
        _positive_int(flat[key], f"{where}: {key}")

    bands = [
        _positive_int(flat[f"freshness.{k}"], f"{where}: freshness.{k}")
        for k in ("fresh_days", "recent_days", "aging_days")
    ]
    if not bands[0] < bands[1] < bands[2]:
        raise RenderError(
            f"{where}: freshness must increase (fresh_days < recent_days < aging_days), "
            f"got {bands}"
        )

    roles = flat["security.admin_roles"]
    if not isinstance(roles, list) or not roles:
        raise RenderError(f"{where}: security.admin_roles must be a non-empty list")
    for i, role in enumerate(roles):
        _ident(role, f"{where}: security.admin_roles[{i}]")

    excluded = flat.get("scope.exclude_databases") or []
    if not isinstance(excluded, list):
        raise RenderError(f"{where}: scope.exclude_databases must be a list")
    for i, name in enumerate(excluded):
        _ident(name, f"{where}: scope.exclude_databases[{i}]")

    if not isinstance(flat["schedule.enabled"], bool):
        raise RenderError(f"{where}: schedule.enabled must be true or false")
    _ident(flat["schedule.warehouse"], f"{where}: schedule.warehouse")
    cron = _one_line(flat["schedule.cron"], f"{where}: schedule.cron")
    if "'" in cron or len(cron.split()) < 6:
        raise RenderError(
            f"{where}: schedule.cron must be five cron fields and a time zone, "
            f"e.g. '0 6 * * * UTC', got {cron!r}"
        )
    _one_line(flat["dashboard.title"], f"{where}: dashboard.title")

    return _validate_rules(flat["layers.rules"], database, where)


def _validate_rules(rules: Any, database: str, where: str) -> list[LayerRule]:
    if not isinstance(rules, list) or not rules:
        raise RenderError(f"{where}: layers.rules must be a non-empty list")
    out: list[LayerRule] = []
    seen: set[int] = set()
    for i, rule in enumerate(rules):
        at = f"{where}: layers.rules[{i}]"
        if not isinstance(rule, dict) or set(rule) != {"priority", "pattern", "layer"}:
            raise RenderError(f"{at}: needs exactly priority, pattern and layer")
        priority = _positive_int(rule["priority"], f"{at}.priority")
        if priority in seen:
            # Two rules at one priority make the winner depend on row order,
            # which Snowflake does not guarantee.
            raise RenderError(f"{at}: priority {priority} is used twice")
        seen.add(priority)
        pattern = _one_line(rule["pattern"], f"{at}.pattern")
        try:
            re.compile(pattern)
        except re.error as exc:
            raise RenderError(f"{at}.pattern: invalid regex: {exc}") from exc
        layer = _one_line(rule["layer"], f"{at}.layer")
        if not LAYER.match(layer) or layer == UNCLASSIFIED:
            raise RenderError(
                f"{at}.layer: {layer!r} must look like '3-CURATED' "
                f"(digit, dash, name) and must not be {UNCLASSIFIED}"
            )
        out.append(LayerRule(priority, pattern, layer))

    # Priority 0 is reserved for the self rule and validation above refuses it
    # for configured rules (priorities are positive), so it always wins.
    out.append(LayerRule(0, f"^{database}[.].*", SELF_LAYER))
    shown = {r.layer for r in out} - {SYSTEM_LAYER} | {UNCLASSIFIED}
    if len(shown) > MAX_LAYERS:
        raise RenderError(
            f"{where}: layers.rules use {len(shown)} layers besides {SYSTEM_LAYER} "
            f"(counting {UNCLASSIFIED}); the dashboard has {MAX_LAYERS} distinct colours. "
            "Fold some layers together."
        )
    return sorted(out, key=lambda r: r.priority)


# --------------------------------------------------------------------------
# Derivation — reads through Values, so feeding a derived value counts as use
# --------------------------------------------------------------------------


def _derive(v: Values, rules: list[LayerRule]) -> None:
    database = str(v["monitor.database"])
    schema = str(v["monitor.schema"])
    v["monitor.fqn"] = f"{database}.{schema}"

    v["security.admin_roles_sql"] = ", ".join(sql_literal(r) for r in v["security.admin_roles"])

    excluded = ["SNOWFLAKE", *[d for d in (v.get("scope.exclude_databases") or [])
                               if d != "SNOWFLAKE"]]
    v["scope.excluded_databases_sql"] = ", ".join(sql_literal(d) for d in excluded)

    # The raw list is consumed through its validated form, `rules`; record the
    # read so the unused-config check does not report it as dead.
    v.used.add("layers.rules")
    # Every layer the dashboard can show, in sort order: the fixed colour domain.
    v["layers.names"] = sorted({r.layer for r in rules} - {SYSTEM_LAYER} | {UNCLASSIFIED})
    v["layers.values_sql"] = ",\n".join(
        f"    ({r.priority}, {sql_literal(r.pattern)}, {sql_literal(r.layer)})" for r in rules
    )

    fresh, recent, aging = (int(v[f"freshness.{k}"]) for k in
                            ("fresh_days", "recent_days", "aging_days"))
    v["freshness.fresh_label"] = f"1-FRESH (<={fresh}d)"
    v["freshness.recent_label"] = f"2-RECENT (<={recent}d)"
    v["freshness.aging_label"] = f"3-AGING (<={aging}d)"
    v["freshness.stale_label"] = f"4-STALE (>{aging}d)"

    # A comment prefix rather than a conditional block, as snow-gent does for the
    # account event table: the disabled form still shows exactly what enabling
    # it would create. The inverse prefix keeps the file non-empty when disabled.
    enabled = bool(v["schedule.enabled"])
    v["schedule.prefix"] = "" if enabled else "-- "
    v["schedule.disabled_prefix"] = "-- " if enabled else ""
