"""The read-only guard is a security boundary, not a convenience.

`query_logs` executes SQL the model wrote, and the model's input includes log
messages that an attacker may control. These tests pin the boundary.
"""

import pytest

from snow_gent.db import _assert_single_select, _strip_comments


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
