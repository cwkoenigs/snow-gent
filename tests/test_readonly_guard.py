"""The read-only guard is a security boundary, not a convenience.

`query_logs` executes SQL the model wrote, and the model's input includes log
messages that an attacker may control. These tests pin the boundary.
"""

import pytest

from snow_gent.db import Db, _assert_single_select, _strip_comments


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1",
        "select * from foo where x = 1",
        "WITH t AS (SELECT 1 AS a) SELECT a FROM t",
        "SELECT 1;",
        "  SELECT 1  ",
    ],
)
def test_valid_reads_are_allowed(sql):
    assert _assert_single_select(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM alerts",
        "DROP TABLE lessons",
        "UPDATE lessons SET active = FALSE",
        "INSERT INTO alerts VALUES (1)",
        "GRANT ALL ON DATABASE x TO ROLE PUBLIC",
        "CALL SYSTEM$SEND_EMAIL('i', 'a@b.c', 's', 'b')",
        "MERGE INTO t USING s ON t.a = s.a",
        "TRUNCATE TABLE episodes",
        "USE ROLE ACCOUNTADMIN",
        "",
        "   ",
    ],
)
def test_writes_are_rejected(sql):
    with pytest.raises(ValueError):
        _assert_single_select(sql)


def test_statement_stacking_is_rejected():
    with pytest.raises(ValueError, match="multiple statements"):
        _assert_single_select("SELECT 1; DROP TABLE lessons")


def test_trailing_semicolon_alone_is_not_stacking():
    assert _assert_single_select("SELECT 1;") == "SELECT 1"


def test_comment_hidden_statement_is_rejected():
    """A comment must not be able to smuggle a second statement past the check."""
    with pytest.raises(ValueError):
        _assert_single_select("SELECT 1 -- harmless\n; DROP TABLE lessons")


def test_block_comment_prefix_is_rejected():
    with pytest.raises(ValueError):
        _assert_single_select("/* SELECT */ DELETE FROM alerts")


def test_strip_comments_removes_both_styles():
    assert _strip_comments("SELECT 1 -- note\n, 2").strip() == "SELECT 1 \n, 2".strip()
    assert "hidden" not in _strip_comments("SELECT /* hidden */ 1")


def test_keyword_inside_an_identifier_is_not_a_false_positive():
    """`updated_at` contains 'update' but is not a write."""
    assert _assert_single_select("SELECT updated_at FROM lessons")


# -- keywords delimited by something other than a space ------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1\nUNION ALL\nSELECT 2\ndelete\nFROM t",
        "SELECT 1\tINSERT\tINTO t",
        "WITH x AS (SELECT 1)\nMERGE\nINTO t USING x ON 1 = 1",
    ],
)
def test_keywords_on_their_own_line_are_still_caught(sql):
    """Matching on " word " missed a keyword delimited by a newline or a tab,
    which is how every multi-line statement is written."""
    with pytest.raises(ValueError, match="disallowed keyword"):
        _assert_single_select(sql)


def test_multiline_reads_are_still_allowed():
    sql = (
        "SELECT error_code,\n       COUNT(*) AS n\nFROM t\n"
        "WHERE msg ILIKE '%copy into%'\nGROUP BY 1"
    )
    assert _assert_single_select(sql)


# -- SYSTEM$ functions: callable from SELECT, and many of them act --------------


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT SYSTEM$CANCEL_ALL_QUERIES(1234)",
        "SELECT SYSTEM$ABORT_SESSION(1234)",
        "SELECT SYSTEM$TASK_DEPENDENTS_ENABLE('db.s.root_task')",
        "SELECT SYSTEM$PIPE_FORCE_RESUME('db.s.p')",
        "select system$cancel_query('01a2')",
        'SELECT "SYSTEM$ABORT_TRANSACTION"(1)',
        "WITH x AS (SELECT SYSTEM$USER_TASK_CANCEL_ONGOING_EXECUTIONS('t') AS r) SELECT r FROM x",
    ],
)
def test_side_effecting_system_functions_are_rejected(sql):
    """Starting with SELECT proves nothing about these. The role cannot do most
    of them anyway — this is the second layer, not the only one."""
    with pytest.raises(ValueError, match="read-only allowlist"):
        _assert_single_select(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT SYSTEM$GET_SERVICE_STATUS('db.s.svc')",
        "SELECT SYSTEM$GET_SERVICE_LOGS('db.s.svc', 0, 'main', 50)",
        "SELECT SYSTEM$CLUSTERING_INFORMATION('db.s.t')",
        "SELECT SYSTEM$TYPEOF(col) FROM t",
        "SELECT SYSTEM$TASK_RUNTIME_INFO('CURRENT_TASK_NAME')",
    ],
)
def test_read_only_system_functions_are_allowed(sql):
    assert _assert_single_select(sql)


# -- bounding what a model-authored query returns ------------------------------


class _Cursor:
    def __init__(self, log, rows):
        self.log, self.rows = log, rows

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        self.log.append(sql)

    def fetchmany(self, n):
        return self.rows[:n]


class _Conn:
    def __init__(self, rows=()):
        self.statements: list[str] = []
        self.rows = list(rows)

    def cursor(self, *args):
        return _Cursor(self.statements, self.rows)


def test_a_limit_is_appended_when_the_statement_has_none():
    conn = _Conn()
    Db(conn).query_readonly("SELECT * FROM t", limit=50)
    assert conn.statements[0].rstrip().endswith("LIMIT 50")


def test_a_multiline_limit_is_not_duplicated():
    """"...\\nLIMIT 10" has no ' limit ' in it. The old substring check appended
    a second LIMIT, and every multi-line query the model wrote was a syntax
    error."""
    conn = _Conn()
    Db(conn).query_readonly("SELECT *\nFROM t\nORDER BY ts DESC\nLIMIT 10", limit=50)
    assert conn.statements[0].lower().count("limit") == 1


def test_a_limit_inside_a_subquery_does_not_count_as_the_outer_bound():
    conn = _Conn()
    Db(conn).query_readonly("SELECT * FROM big JOIN (SELECT id FROM t LIMIT 5) s USING (id)", 50)
    assert conn.statements[0].rstrip().endswith("LIMIT 50")


def test_rows_are_capped_even_when_the_model_writes_its_own_limit():
    conn = _Conn(rows=[{"n": i} for i in range(5000)])
    rows = Db(conn).query_readonly("SELECT n FROM t LIMIT 1000000", limit=100)
    assert len(rows) == 100
