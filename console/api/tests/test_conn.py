"""The connection guard.

Written after the local console wedged: one Snowflake query stopped returning,
every subsequent request blocked on the shared lock, uvicorn's sync threadpool
filled with blocked threads, and the process stopped answering anything at all
— including /healthz. A dashboard that hangs forever when a query stalls is the
wrong failure mode; it must give up and say so.
"""

from __future__ import annotations

import threading
import time

import pytest

from snow_gent_console.conn import QueryBusyError, ReadOnlyDb


def _db() -> ReadOnlyDb:
    # Config is never touched: every test here holds the lock, so no connection
    # is ever opened.
    return ReadOnlyDb(cfg=None)  # type: ignore[arg-type]


def test_a_wedged_query_does_not_block_forever(monkeypatch):
    monkeypatch.setattr("snow_gent_console.conn.LOCK_WAIT_SECONDS", 0.25)
    db = _db()

    db._lock.acquire()  # stand in for a query that never returns
    try:
        started = time.monotonic()
        with pytest.raises(QueryBusyError):
            db.query("SELECT 1")
        assert time.monotonic() - started < 5, "should give up promptly, not hang"
    finally:
        db._lock.release()


def test_the_lock_is_released_after_a_failed_query(monkeypatch):
    """A raising query must not leave the lock held — that is how one bad query
    turns into a permanently wedged process."""
    monkeypatch.setattr("snow_gent_console.conn.LOCK_WAIT_SECONDS", 0.25)
    db = _db()

    def boom(_self):
        raise RuntimeError("connection refused")

    monkeypatch.setattr(ReadOnlyDb, "_ensure_connection", boom)

    with pytest.raises(RuntimeError):
        db.query("SELECT 1")

    assert db._lock.acquire(timeout=1), "lock was still held after the query failed"
    db._lock.release()


def test_waiting_requests_proceed_once_the_lock_frees(monkeypatch):
    monkeypatch.setattr("snow_gent_console.conn.LOCK_WAIT_SECONDS", 5)
    db = _db()
    monkeypatch.setattr(ReadOnlyDb, "_ensure_connection", lambda _self: _FakeConn())

    db._lock.acquire()
    result: list = []

    def worker():
        try:
            result.append(db.query("SELECT 1"))
        except Exception as exc:  # noqa: BLE001 - recorded for the assertion
            result.append(exc)

    thread = threading.Thread(target=worker)
    thread.start()
    time.sleep(0.2)
    db._lock.release()
    thread.join(timeout=5)

    assert result and not isinstance(result[0], Exception)


class _FakeCursor:
    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def execute(self, *_args, **_kwargs):
        return None

    def fetchall(self):
        return [{"X": 1}]


class _FakeConn:
    def cursor(self, *_args, **_kwargs):
        return _FakeCursor()
