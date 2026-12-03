"""The view catalog: one YAML file per monitored view, compiled into SETUP().

A view declares its columns once and lists candidate sources best-first. The
procedure tries them in order and keeps the first that builds *and* has the
declared columns; a STUB with exactly those columns is appended to every view
here, so the dashboard always has something with the right shape to read.

Two things v1 left to discipline are structural here:

- **The stub is generated from the columns**, so it cannot drift from them.
- **Candidate SQL is compiled into the procedure body**, not read from a table at
  run time. SETUP() runs with the caller's rights — usually an admin role — and
  executes this text. If it came from a table, anyone able to INSERT a row could
  run SQL as whoever called SETUP() next. Compiled in, changing what SETUP()
  executes requires replacing the procedure, i.e. owning it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from snow_core.templates import TOKEN, RenderError, render_text, sql_literal

SOURCES = ("ACCOUNT_USAGE", "INFO_SCHEMA_PER_DB", "INFO_SCHEMA_FUNCTION", "DERIVED")
STUB = "STUB"

# Built by SETUP() itself from catalog views, after the catalog loop.
DERIVED_VIEWS = ("V_OBJECT_INVENTORY", "V_BUILD_STATUS")

VIEW_NAME = re.compile(r"^V_[A-Z0-9_]+$")
COLUMN = re.compile(r"^[A-Z_][A-Z0-9_]*$")
COLUMN_TYPE = re.compile(r"^[A-Z_]+(\(\d+(,\s?\d+)?\))?$")
STARTS_AS_QUERY = re.compile(r"^\s*(SELECT|WITH)\b", re.IGNORECASE)
ACCOUNT_USAGE_VIEW = re.compile(r"SNOWFLAKE\.ACCOUNT_USAGE\.([A-Z_]+)", re.IGNORECASE)
VIEW_REF = re.compile(r"\bV_[A-Z0-9_]+\b")

VIEW_KEYS = {"name", "order", "purpose", "window", "columns", "candidates", "upgrade_hint"}
CANDIDATE_KEYS = {"source", "sql", "max_days"}

DEFAULT_HINT = "GRANT IMPORTED PRIVILEGES ON DATABASE SNOWFLAKE TO ROLE {ROLE}"


@dataclass(frozen=True)
class CandidateSpec:
    source: str
    sql: str
    max_days: int | None


@dataclass(frozen=True)
class ViewSpec:
    name: str
    order: int
    purpose: str
    columns: tuple[tuple[str, str], ...]
    window: str | None
    upgrade_hint: str | None
    candidates: tuple[CandidateSpec, ...]
    path: Path

    @property
    def column_names(self) -> tuple[str, ...]:
        return tuple(name for name, _ in self.columns)


@dataclass(frozen=True)
class Candidate:
    """One row of SETUP()'s candidate table, fully rendered."""

    view: str
    order: int
    priority: int
    source: str
    window_days: int | None
    expected_columns: str
    best_source: str
    upgrade_hint: str | None
    sql: str


# --------------------------------------------------------------------------
# Loading and structural validation (no config needed)
# --------------------------------------------------------------------------


def load_catalog(directory: Path) -> list[ViewSpec]:
    paths = sorted(directory.glob("*.yml"))
    if not paths:
        raise RenderError(f"no catalog files (*.yml) under {directory}")
    views = [_load_view(p) for p in paths]

    names = [v.name for v in views]
    dupes = sorted({n for n in names if names.count(n) > 1})
    if dupes:
        raise RenderError(f"catalog: view name(s) declared twice: {dupes}")
    orders = [v.order for v in views]
    dup_orders = sorted({o for o in orders if orders.count(o) > 1})
    if dup_orders:
        raise RenderError(f"catalog: order value(s) used twice: {dup_orders}")

    # A candidate that reads another catalog view must run after it, or on a
    # fresh account it reads a view that does not exist yet and falls through.
    order_of = {v.name: v.order for v in views}
    for view in views:
        for cand in view.candidates:
            for ref in set(VIEW_REF.findall(cand.sql)) & set(order_of):
                if ref != view.name and order_of[ref] >= view.order:
                    raise RenderError(
                        f"{view.path}: {cand.source} reads {ref} (order {order_of[ref]}), "
                        f"which is not built before {view.name} (order {view.order})"
                    )
    return sorted(views, key=lambda v: v.order)


def _one_line(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise RenderError(f"{where}: must be a non-empty string")
    if any(ord(ch) < 32 for ch in value):
        raise RenderError(f"{where}: must be a single line")
    return value.strip()


def _load_view(path: Path) -> ViewSpec:
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise RenderError(f"{path} is not valid YAML: {exc}") from exc
    if not isinstance(doc, dict):
        raise RenderError(f"{path}: must be a mapping")
    unknown = set(doc) - VIEW_KEYS
    if unknown:
        raise RenderError(f"{path}: unknown key(s) {sorted(unknown)}; allowed: {sorted(VIEW_KEYS)}")

    name = str(doc.get("name", ""))
    if not VIEW_NAME.match(name):
        raise RenderError(f"{path}: name {name!r} must look like V_SOMETHING (uppercase)")
    if name in DERIVED_VIEWS:
        raise RenderError(f"{path}: {name} is built by SETUP() itself and cannot be declared")

    order = doc.get("order")
    if isinstance(order, bool) or not isinstance(order, int) or order <= 0:
        raise RenderError(f"{path}: order must be a positive integer")

    purpose = _one_line(doc.get("purpose"), f"{path}: purpose")

    window = doc.get("window")
    if window is not None and not (isinstance(window, str) and window.startswith("windows.")):
        raise RenderError(f"{path}: window must name a monitor.yml key under windows.")

    hint = doc.get("upgrade_hint")
    if hint is not None:
        hint = _one_line(hint, f"{path}: upgrade_hint")

    columns = _columns(doc.get("columns"), path)
    candidates = _candidates(doc.get("candidates"), path)
    return ViewSpec(name, order, purpose, columns, window, hint, candidates, path)


def _columns(raw: Any, path: Path) -> tuple[tuple[str, str], ...]:
    if not isinstance(raw, list) or not raw:
        raise RenderError(f"{path}: columns must be a non-empty list")
    out: list[tuple[str, str]] = []
    for i, col in enumerate(raw):
        if not isinstance(col, dict) or set(col) != {"name", "type"}:
            raise RenderError(f"{path}: columns[{i}] needs exactly name and type")
        name, ctype = str(col["name"]), str(col["type"]).upper().replace(" ", "")
        if not COLUMN.match(name):
            raise RenderError(f"{path}: columns[{i}] name {name!r} must be an uppercase identifier")
        if not COLUMN_TYPE.match(ctype):
            raise RenderError(f"{path}: columns[{i}] type {ctype!r} is not a plain SQL type")
        out.append((name, ctype))
    names = [n for n, _ in out]
    if len(set(names)) != len(names):
        raise RenderError(f"{path}: a column name is declared twice")
    return tuple(out)


def _candidates(raw: Any, path: Path) -> tuple[CandidateSpec, ...]:
    if not isinstance(raw, list) or not raw:
        raise RenderError(f"{path}: candidates must be a non-empty list (best source first)")
    out: list[CandidateSpec] = []
    for i, cand in enumerate(raw):
        at = f"{path}: candidates[{i}]"
        if not isinstance(cand, dict) or not {"source", "sql"} <= set(cand) <= CANDIDATE_KEYS:
            raise RenderError(f"{at}: needs source and sql (and optionally max_days)")
        source = str(cand["source"])
        if source == STUB:
            raise RenderError(f"{at}: STUB is generated from columns; do not declare it")
        if source not in SOURCES:
            raise RenderError(f"{at}: source {source!r} must be one of {SOURCES}")
        sql = str(cand["sql"]).strip()
        _check_sql(sql, source, at)
        max_days = cand.get("max_days")
        if max_days is not None and (
            isinstance(max_days, bool) or not isinstance(max_days, int) or max_days <= 0
        ):
            raise RenderError(f"{at}: max_days must be a positive integer")
        out.append(CandidateSpec(source, sql, max_days))
    sources = [c.source for c in out]
    if len(set(sources)) != len(sources):
        raise RenderError(f"{path}: a source is listed twice; BUILD_LOG could not tell them apart")
    return tuple(out)


def _check_sql(sql: str, source: str, at: str) -> None:
    if not STARTS_AS_QUERY.match(sql):
        raise RenderError(f"{at}: sql must be a query (start with SELECT or WITH)")
    # The text is spliced into `CREATE VIEW ... AS <sql>` and `SELECT 1 FROM (<sql>)`.
    # A semicolon would end the statement early; it is also how a second
    # statement gets stacked onto the first.
    if ";" in sql:
        raise RenderError(f"{at}: sql must not contain ';'")
    # The candidates are compiled into a $$-delimited procedure body.
    if "$$" in sql:
        raise RenderError(f"{at}: sql must not contain '$$'")
    has_db = "{DB}" in sql
    if source == "INFO_SCHEMA_PER_DB" and not has_db:
        raise RenderError(f"{at}: INFO_SCHEMA_PER_DB sql must use {{DB}} for the database")
    if source != "INFO_SCHEMA_PER_DB" and has_db:
        raise RenderError(f"{at}: only INFO_SCHEMA_PER_DB sql may use {{DB}}")


# --------------------------------------------------------------------------
# Compiling against a config
# --------------------------------------------------------------------------


def stub_sql(columns: tuple[tuple[str, str], ...]) -> str:
    cols = ", ".join(f"NULL::{ctype} AS {name}" for name, ctype in columns)
    return f"SELECT {cols} WHERE FALSE"


def expected_columns(columns: tuple[tuple[str, str], ...]) -> str:
    """The comparison key SETUP() checks a built view against: names, sorted.

    Sorted rather than positional because dashboard queries select by name; a
    candidate with the right columns in a different order is not broken. Types
    are not compared: NUMBER(38,0) against NUMBER(38,9) is not a failure worth
    falling back to an empty stub over.
    """
    return ",".join(sorted(name for name, _ in columns))


def compile_catalog(views: list[ViewSpec], values: dict[str, Any]) -> list[Candidate]:
    rows: list[Candidate] = []
    for view in views:
        configured = None
        if view.window is not None:
            if view.window not in values:
                raise RenderError(f"{view.path}: window {view.window!r} is not in monitor.yml")
            configured = int(values[view.window])

        best = view.candidates[0].source
        hint = view.upgrade_hint
        if hint is None and best == "ACCOUNT_USAGE":
            reads = sorted({m.upper() for m in ACCOUNT_USAGE_VIEW.findall(view.candidates[0].sql)})
            hint = f"{DEFAULT_HINT} (reads ACCOUNT_USAGE.{', '.join(reads)})"
        expected = expected_columns(view.columns)

        for priority, cand in enumerate(view.candidates, start=1):
            effective = None
            extra: dict[str, Any] = {}
            if configured is not None:
                effective = min(configured, cand.max_days) if cand.max_days else configured
                extra["window_days"] = effective
            uses_window = "window_days" in TOKEN.findall(cand.sql)
            sql = render_text(cand.sql, values, f"{view.path} [{cand.source}]", extra)
            rows.append(Candidate(
                view=view.name, order=view.order, priority=priority, source=cand.source,
                window_days=effective if uses_window else None,
                expected_columns=expected, best_source=best, upgrade_hint=hint, sql=sql,
            ))
        rows.append(Candidate(
            view=view.name, order=view.order, priority=len(view.candidates) + 1, source=STUB,
            window_days=None, expected_columns=expected, best_source=best,
            upgrade_hint=hint, sql=stub_sql(view.columns),
        ))
    return rows


def _lit(value: Any) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, int):
        return str(value)
    return sql_literal(str(value))


def candidates_values_sql(rows: list[Candidate]) -> str:
    """The VALUES rows SETUP() loads into its session-scoped candidate table."""
    return ",\n".join(
        "        (" + ", ".join(_lit(x) for x in (
            r.order, r.view, r.priority, r.source, r.window_days,
            r.expected_columns, r.best_source, r.upgrade_hint, r.sql,
        )) + ")"
        for r in rows
    )
