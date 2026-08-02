"""Fingerprint stability is load-bearing.

If fingerprints are not stable across occurrences, suppressions never match and
learned lessons never apply. If they are too aggressive, unrelated errors get
merged and one suppression silences several real problems. These tests pin both
ends.
"""

from snow_gent.fingerprint import fingerprint, normalize


def test_identical_messages_share_a_fingerprint():
    msg = "Object 'RAW.EVENTS' does not exist or not authorized."
    assert fingerprint("query_history", msg) == fingerprint("query_history", msg)


def test_varying_ids_are_normalised_away():
    a = "Query 01b2c3d4-1111-2222-3333-444455556666 failed after 42 seconds"
    b = "Query 09f8e7d6-9999-8888-7777-666655554444 failed after 137 seconds"
    assert fingerprint("query_history", a) == fingerprint("query_history", b)


def test_timestamps_are_normalised_away():
    a = "Load failed at 2026-08-01T02:15:33.123Z for batch 991"
    b = "Load failed at 2026-08-02T02:15:41.887Z for batch 992"
    assert fingerprint("event_table", a) == fingerprint("event_table", b)


def test_different_errors_do_not_collide():
    a = "Object 'RAW.EVENTS' does not exist or not authorized."
    b = "Numeric value 'abc' is not recognized"
    assert fingerprint("query_history", a) != fingerprint("query_history", b)


def test_scope_separates_identical_messages():
    """The same error from two different tasks is two different problems."""
    msg = "Statement reached its statement or system defined timeout"
    assert fingerprint("task_history", msg, scope="DB.SC.TASK_A") != fingerprint(
        "task_history", msg, scope="DB.SC.TASK_B"
    )


def test_source_separates_identical_messages():
    msg = "Insufficient privileges to operate on table"
    assert fingerprint("query_history", msg) != fingerprint("event_table", msg)


def test_normalize_collapses_quoted_literals():
    assert normalize("Object 'A' missing") == normalize("Object 'B' missing")


def test_normalize_is_bounded():
    assert len(normalize("x" * 5000)) <= 512


def test_empty_message_is_safe():
    assert normalize("") == ""
    assert len(fingerprint("event_table", "")) == 16
