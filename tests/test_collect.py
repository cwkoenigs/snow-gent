"""Collection: what gets read, what is left out on purpose, and how it is bounded.

The collectors are SQL, so these tests assert on the statements issued rather
than on results. Each assertion is a way the monitor used to be blind or loud.
"""

from datetime import UTC, datetime, timedelta

from snow_core.db import QUERY_TAG
from snow_gent.collect import (
    MAX_SAMPLE_FIELD_CHARS,
    _collect_event_table,
    _collect_query_history,
    _collect_task_history,
    _merge,
)
from snow_gent.fingerprint import fingerprint

START = datetime(2026, 8, 1, 12, 0, tzinfo=UTC)
END = START + timedelta(minutes=15)


def issued(collector, fake_db, cfg):
    db = fake_db()
    collector(db, cfg, START, END)
    return db.queries[0]


# -- the agent must not monitor itself ----------------------------------------


def test_query_history_leaves_out_the_agents_own_statements(make_config, fake_db):
    """A query the model wrote badly fails and lands in QUERY_HISTORY. Read back
    next cycle, it gets triaged by a model that may write another one."""
    sql, params = issued(_collect_query_history, fake_db, make_config())
    assert params["tag"] == QUERY_TAG
    assert "QUERY_TAG" in sql and "CURRENT_USER()" in sql


def test_event_table_leaves_out_the_agents_own_service(make_config, fake_db, monkeypatch):
    """The service spec exports the container's logs to the same event table."""
    monkeypatch.setenv("SNOWFLAKE_SERVICE_NAME", "SNOW_GENT_SVC")
    sql, params = issued(_collect_event_table, fake_db, make_config())
    assert params["own_service"] == "SNOW_GENT_SVC"
    assert "snow.service.name" in sql.split("WHERE")[1]


def test_event_table_excludes_nothing_outside_spcs(make_config, fake_db, monkeypatch):
    monkeypatch.delenv("SNOWFLAKE_SERVICE_NAME", raising=False)
    sql, params = issued(_collect_event_table, fake_db, make_config())
    assert "own_service" not in params
    assert "snow.service.name" not in sql.split("WHERE")[1]


# -- coverage -----------------------------------------------------------------


def test_task_history_catches_auto_suspended_tasks(make_config, fake_db):
    """FAILED_AND_AUTO_SUSPENDED means the task will not run again until a human
    resumes it. Filtering on STATE = 'FAILED' alone never saw it."""
    sql, _ = issued(_collect_task_history, fake_db, make_config())
    assert "'FAILED_AND_AUTO_SUSPENDED'" in sql


def test_task_history_windows_on_completion_not_schedule(make_config, fake_db):
    """A task scheduled before the window that fails inside it is otherwise
    invisible at every cycle: EXECUTING while in range, out of range once
    FAILED."""
    sql, params = issued(_collect_task_history, fake_db, make_config())
    assert "COMPLETED_TIME >= %(start)s" in sql and "COMPLETED_TIME <  %(end)s" in sql
    assert params["scheduled_from"] < params["start"]


def test_query_history_requests_the_maximum_before_filtering(make_config, fake_db):
    """RESULT_LIMIT applies to all queries, before the error filter."""
    sql, _ = issued(_collect_query_history, fake_db, make_config())
    assert "RESULT_LIMIT         => 10000" in sql


# -- bounding -----------------------------------------------------------------


def test_oversized_messages_are_clipped_in_samples():
    """Samples go into the prompt and into EVIDENCE. One multi-megabyte stack
    trace used to blow the context on every cycle it stayed in the window."""
    huge = "ValueError: bad row " + "x" * 2_000_000
    groups: dict = {}
    _merge(groups, [{"source": "event_table", "ts": START, "message": huge, "scope": "svc"}])

    group = next(iter(groups.values()))
    assert len(group.sample_message) < MAX_SAMPLE_FIELD_CHARS + 100
    assert len(group.samples[0]["message"]) < MAX_SAMPLE_FIELD_CHARS + 100
    assert "truncated" in group.samples[0]["message"]


def test_clipping_does_not_change_the_fingerprint():
    """Fingerprints key every suppression and lesson. The signature must come
    from the full message, with clipping applied only to what is stored."""
    # A quoted literal that spans the clip point: clipping first would leave an
    # unterminated quote and normalise differently.
    message = "Failed to parse '" + "a" * (MAX_SAMPLE_FIELD_CHARS * 2) + "' at row 12"
    groups: dict = {}
    _merge(groups, [{"source": "event_table", "ts": START, "message": message, "scope": "svc"}])

    assert list(groups) == [fingerprint("event_table", message, scope="svc")]


def test_other_long_fields_are_clipped_too():
    groups: dict = {}
    row = {
        "source": "query_history", "ts": START, "message": "boom", "scope": "1|WH",
        "query_text": "SELECT " + "c, " * 100_000,
    }
    _merge(groups, [row])
    assert len(next(iter(groups.values())).samples[0]["query_text"]) < MAX_SAMPLE_FIELD_CHARS + 100
