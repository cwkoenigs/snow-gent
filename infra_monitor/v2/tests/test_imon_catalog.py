"""The catalog contract: every view has a stub with its declared columns, candidate
SQL is a single query, and SETUP() never executes SQL read from a table."""

import re
import textwrap

import pytest
from helpers import paths_for

from imon import build
from imon.build import ROOT
from imon.catalog import STUB, compile_catalog, expected_columns, load_catalog, stub_sql
from imon.config import load
from snow_core.templates import RenderError, sql_literal
from snow_core.testing import unescape_sql_literal


@pytest.fixture(scope="module")
def shipped(tmp_path_factory):
    return build.render(paths_for(tmp_path_factory.mktemp("cat")), write=False)


def _procedure(result) -> str:
    return next(t for p, t in result.sql.items() if p.name == "10_setup_procedure.sql")


def _write_view(directory, name, body):
    directory.mkdir(exist_ok=True)
    (directory / name).write_text(textwrap.dedent(body), encoding="utf-8")


GOOD = """\
    name: V_GOOD
    order: 10
    purpose: A test view.
    columns:
      - {name: A, type: STRING}
      - {name: B, type: NUMBER}
    candidates:
      - source: ACCOUNT_USAGE
        sql: SELECT 'x' AS A, 1 AS B FROM SNOWFLAKE.ACCOUNT_USAGE.TABLES
"""


# --- the stub ---------------------------------------------------------------


def test_every_view_ends_in_a_stub_with_exactly_its_columns(shipped):
    for view in shipped.views:
        rows = [c for c in shipped.candidates if c.view == view.name]
        assert rows[-1].source == STUB, view.name
        names = re.findall(r"AS (\w+)", rows[-1].sql)
        assert tuple(names) == view.column_names, view.name
        assert rows[-1].expected_columns == expected_columns(view.columns)


def test_stub_returns_no_rows_and_keeps_types():
    assert stub_sql((("A", "STRING"), ("B", "NUMBER(38,9)"))) == (
        "SELECT NULL::STRING AS A, NULL::NUMBER(38,9) AS B WHERE FALSE")


def test_expected_columns_are_sorted_names():
    assert expected_columns((("B", "NUMBER"), ("A", "STRING"))) == "A,B"


def test_declaring_a_stub_is_refused(tmp_path):
    _write_view(tmp_path / "c", "v.yml", GOOD.replace("ACCOUNT_USAGE\n", "STUB\n", 1))
    with pytest.raises(RenderError, match="STUB is generated"):
        load_catalog(tmp_path / "c")


# --- what candidate SQL may contain ----------------------------------------


@pytest.mark.parametrize("sql, match", [
    ("SELECT 1 AS A, 2 AS B; DROP TABLE X", "must not contain ';'"),
    ("SELECT 1 AS A, 2 AS B $$", "must not contain '\\$\\$'"),
    ("DELETE FROM X", "must be a query"),
    ("SELECT 1 AS A, 2 AS B FROM {DB}.INFORMATION_SCHEMA.TABLES", "only INFO_SCHEMA_PER_DB"),
])
def test_candidate_sql_guards(tmp_path, sql, match):
    body = GOOD.replace(
        "SELECT 'x' AS A, 1 AS B FROM SNOWFLAKE.ACCOUNT_USAGE.TABLES", f'"{sql}"')
    _write_view(tmp_path / "c", "v.yml", body)
    with pytest.raises(RenderError, match=match):
        load_catalog(tmp_path / "c")


def test_per_db_source_must_use_the_placeholder(tmp_path):
    _write_view(tmp_path / "c", "v.yml", GOOD.replace("ACCOUNT_USAGE\n", "INFO_SCHEMA_PER_DB\n", 1))
    with pytest.raises(RenderError, match="must use"):
        load_catalog(tmp_path / "c")


def test_unknown_keys_are_refused(tmp_path):
    _write_view(tmp_path / "c", "v.yml", GOOD + "    candiates: []\n")
    with pytest.raises(RenderError, match="unknown key"):
        load_catalog(tmp_path / "c")


def test_reading_a_view_built_later_is_refused(tmp_path):
    _write_view(tmp_path / "c", "a.yml", GOOD)
    _write_view(tmp_path / "c", "b.yml", GOOD.replace("V_GOOD", "V_EARLY").replace(
        "order: 10", "order: 5").replace(
        "SNOWFLAKE.ACCOUNT_USAGE.TABLES", "<% monitor.fqn %>.V_GOOD"))
    with pytest.raises(RenderError, match="not built before"):
        load_catalog(tmp_path / "c")


def test_derived_view_names_are_reserved(tmp_path):
    _write_view(tmp_path / "c", "v.yml", GOOD.replace("V_GOOD", "V_BUILD_STATUS"))
    with pytest.raises(RenderError, match="built by SETUP"):
        load_catalog(tmp_path / "c")


# --- windows ----------------------------------------------------------------


def test_window_is_clamped_to_what_a_source_can_serve(shipped):
    rows = {(c.view, c.source): c for c in shipped.candidates}
    assert rows[("V_QUERY_HEALTH_DAILY", "ACCOUNT_USAGE")].window_days == 30
    assert rows[("V_QUERY_HEALTH_DAILY", "INFO_SCHEMA_FUNCTION")].window_days == 6
    assert "-6," in rows[("V_QUERY_HEALTH_DAILY", "INFO_SCHEMA_FUNCTION")].sql
    assert rows[("V_QUERY_HEALTH_DAILY", STUB)].window_days is None


def test_window_is_recorded_only_where_the_sql_uses_it(shipped):
    for cand in shipped.candidates:
        if cand.view in {"V_OBJECT_INVENTORY_BASE", "V_STORAGE_BY_DATABASE", "V_USERS"}:
            assert cand.window_days is None


def test_window_token_without_a_window_is_an_error(tmp_path):
    body = GOOD.replace("TABLES", "TABLES WHERE X > <% window_days %>")
    _write_view(tmp_path / "c", "v.yml", body)
    cfg = load(paths_for(tmp_path).config)
    with pytest.raises(RenderError, match="window_days"):
        compile_catalog(load_catalog(tmp_path / "c"), cfg.values)


# --- the injection invariant ------------------------------------------------


def _executable(sql: str) -> str:
    return "\n".join(line.split("--", 1)[0] for line in sql.splitlines())


def test_setup_never_reads_sql_from_a_permanent_table(shipped):
    proc = _executable(_procedure(shipped))
    # v1 executed SQL_TEXT read from VIEW_CANDIDATES, which anyone with INSERT
    # could write; SETUP() runs with the caller's (admin) rights.
    assert "VIEW_CANDIDATES" not in proc
    creates = re.findall(r"CREATE OR REPLACE (\w+ )?TABLE \S+SETUP_CANDIDATES", proc)
    assert creates == ["TEMPORARY "]
    # SQL_TEXT is only ever selected from the compiled-in VALUES or the temp table.
    sources = {m.group(1) for m in re.finditer(r"\bSQL_TEXT\s+FROM\s+(\S+)", proc)}
    assert sources == {"VALUES", "INFRA_MONITOR.CORE.SETUP_CANDIDATES"}


def test_every_candidate_is_compiled_into_the_procedure_verbatim(shipped):
    proc = _procedure(shipped)
    for cand in shipped.candidates:
        literal = sql_literal(cand.sql)
        assert literal in proc, (cand.view, cand.source)
        assert unescape_sql_literal(literal) == cand.sql


def test_shipped_catalog_has_no_semicolons_or_dollar_quotes():
    for path in (ROOT / "catalog").glob("*.yml"):
        for view in load_catalog(ROOT / "catalog"):
            for cand in view.candidates:
                assert ";" not in cand.sql and "$$" not in cand.sql, path
