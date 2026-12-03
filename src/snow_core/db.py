"""Snowflake connection and query helpers.

Two auth paths:

  * Inside SPCS, Snowflake mounts a short-lived OAuth token at
    /snowflake/session/token and sets SNOWFLAKE_ACCOUNT / SNOWFLAKE_HOST. The
    container authenticates as the service's owner role with no secret of its
    own. This is the intended production path.

  * Locally, fall back to key-pair (preferred) or password auth from the
    environment.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Protocol

import snowflake.connector


class ConnectionSettings(Protocol):
    """What `connect` needs. Each piece's own config satisfies this."""

    database: str
    schema: str
    warehouse: str
    role: str


log = logging.getLogger(__name__)

SPCS_TOKEN_PATH = Path("/snowflake/session/token")

# Stamped on every statement any piece of this repo runs. The agent's
# query_history collector uses it to leave these out of what it monitors:
# otherwise a statement that failed here would be picked up as an error to
# triage, by a model that may then write another failing statement about it.
QUERY_TAG = "snow-gent"

# The longest any one statement may run. Nothing issued here legitimately takes
# this long; a statement that does is stuck, and without a bound it holds a
# single-threaded service loop forever while its health check keeps answering.
STATEMENT_TIMEOUT_SECONDS = 600


def _spcs_token() -> str | None:
    try:
        return SPCS_TOKEN_PATH.read_text().strip()
    except OSError:
        return None


def _private_key_bytes() -> bytes | None:
    path = os.environ.get("SNOWFLAKE_PRIVATE_KEY_PATH")
    if not path:
        return None
    from cryptography.hazmat.primitives import serialization

    passphrase = os.environ.get("SNOWFLAKE_PRIVATE_KEY_PASSPHRASE")
    key = serialization.load_pem_private_key(
        Path(path).read_bytes(),
        password=passphrase.encode() if passphrase else None,
    )
    return key.private_bytes(
        encoding=serialization.Encoding.DER,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )


def connect(cfg: ConnectionSettings) -> snowflake.connector.SnowflakeConnection:
    """Open a connection using whichever credential path is available."""
    base: dict[str, Any] = {
        "database": cfg.database,
        "schema": cfg.schema,
        "warehouse": cfg.warehouse,
        "client_session_keep_alive": True,
        "application": "snow_gent",
        # Bound connection attempts too: a login that never returns stalls the
        # loop exactly as a stuck statement does.
        "login_timeout": 60,
        "session_parameters": {
            "QUERY_TAG": QUERY_TAG,
            "STATEMENT_TIMEOUT_IN_SECONDS": STATEMENT_TIMEOUT_SECONDS,
        },
    }

    token = _spcs_token()
    if token:
        log.info("authenticating via SPCS OAuth token")
        return snowflake.connector.connect(
            account=os.environ["SNOWFLAKE_ACCOUNT"],
            host=os.environ.get("SNOWFLAKE_HOST"),
            authenticator="oauth",
            token=token,
            # The service's owner role is implied by the token; do not override.
            **base,
        )

    account = os.environ.get("SNOWFLAKE_ACCOUNT")
    user = os.environ.get("SNOWFLAKE_USER")
    if not account or not user:
        raise RuntimeError(
            "No SPCS token found and SNOWFLAKE_ACCOUNT/SNOWFLAKE_USER are unset. "
            "Set them (plus a key-pair or password) for local runs."
        )

    key = _private_key_bytes()
    if key:
        log.info("authenticating via key-pair as %s", user)
        return snowflake.connector.connect(
            account=account, user=user, private_key=key, role=cfg.role, **base
        )

    password = os.environ.get("SNOWFLAKE_PASSWORD")
    if not password:
        raise RuntimeError(
            "No credential found. Set SNOWFLAKE_PRIVATE_KEY_PATH (preferred) "
            "or SNOWFLAKE_PASSWORD."
        )
    log.warning("authenticating via password as %s; prefer key-pair auth", user)
    return snowflake.connector.connect(
        account=account, user=user, password=password, role=cfg.role, **base
    )


class Db:
    """Thin wrapper returning dict rows, with a read-only escape hatch.

    `query_readonly` runs SQL that was not written by a person who can be
    trusted with it — the agent's SQL tool is the case it exists for. It
    refuses anything that is not a single SELECT/WITH statement, so a
    prompt-injected log line cannot talk a model into mutating anything.
    """

    def __init__(self, conn: snowflake.connector.SnowflakeConnection) -> None:
        self.conn = conn

    def query(self, sql: str, params: Sequence[Any] | dict[str, Any] | None = None) -> list[dict]:
        with self.conn.cursor(snowflake.connector.DictCursor) as cur:
            cur.execute(sql, params)
            return cur.fetchall()

    def execute(self, sql: str, params: Sequence[Any] | dict[str, Any] | None = None) -> None:
        with self.conn.cursor() as cur:
            cur.execute(sql, params)

    def executemany(self, sql: str, rows: Sequence[dict[str, Any]]) -> None:
        """Run one INSERT ... VALUES for many rows.

        The connector folds these into multi-row inserts. Writing a few
        thousand rows one statement at a time takes minutes and that many
        round trips; this takes one.
        """
        if not rows:
            return
        with self.conn.cursor() as cur:
            cur.executemany(sql, list(rows))

    def scalar(self, sql: str, params: Sequence[Any] | dict[str, Any] | None = None) -> Any:
        with self.conn.cursor() as cur:
            cur.execute(sql, params)
            row = cur.fetchone()
            return row[0] if row else None

    def query_readonly(self, sql: str, limit: int = 200) -> list[dict]:
        """Run a model-authored query after validating it is read-only.

        Bounded twice. A LIMIT is appended when the statement does not already
        end in one, so the warehouse does not compute rows nobody will read;
        and `fetchmany` caps what crosses the wire regardless, because a LIMIT
        the model wrote itself can be any number it likes.
        """
        cleaned = _assert_single_select(sql)
        if not _TRAILING_LIMIT.search(cleaned):
            cleaned = f"{cleaned}\nLIMIT {int(limit)}"
        with self.conn.cursor(snowflake.connector.DictCursor) as cur:
            cur.execute(cleaned)
            return cur.fetchmany(int(limit))

    def close(self) -> None:
        try:
            self.conn.close()
        except Exception:  # noqa: BLE001 - closing must never mask a real error
            log.debug("error closing connection", exc_info=True)


# Matches a LIMIT (or FETCH) clause that closes the *outer* statement. Anchored
# to the end so a LIMIT inside a subquery or CTE does not count, and \b/\s
# rather than a literal space so "...\nLIMIT 10" is recognised — models write
# multi-line SQL, and appending a second LIMIT to it is a syntax error.
_TRAILING_LIMIT = re.compile(
    r"\b(?:limit\s+\d+(?:\s+offset\s+\d+)?"
    r"|fetch\s+(?:first|next)?\s*\d+\s*(?:rows?)?(?:\s+only)?)\s*$",
    re.IGNORECASE,
)

_FORBIDDEN = (
    "insert", "update", "delete", "merge", "truncate", "drop", "create", "alter",
    "grant", "revoke", "call", "execute", "copy", "put", "get", "remove", "undrop",
    "unset", "set", "use", "begin", "commit", "rollback",
)

_WHITESPACE = re.compile(r"\s+")

# SYSTEM$ functions are callable from a plain SELECT, and many of them act:
# SYSTEM$CANCEL_ALL_QUERIES, SYSTEM$ABORT_SESSION, SYSTEM$TASK_DEPENDENTS_ENABLE,
# SYSTEM$PIPE_FORCE_RESUME. "The statement starts with SELECT" says nothing
# about those. Allow the ones that only read and refuse the rest — an allowlist,
# because Snowflake adds system functions faster than a denylist can track.
_SYSTEM_FUNCTION = re.compile(r"system\$\w+", re.IGNORECASE)
_READ_ONLY_SYSTEM_PREFIXES = ("system$get_", "system$explain_")
_READ_ONLY_SYSTEM_FUNCTIONS = frozenset(
    {
        "system$clustering_depth",
        "system$clustering_information",
        "system$clustering_ratio",
        "system$current_user_task_name",
        "system$last_change_commit_time",
        "system$pipe_status",
        "system$stream_has_data",
        "system$task_runtime_info",
        "system$typeof",
    }
)


def _assert_single_select(sql: str) -> str:
    """Reject anything that is not one read-only statement.

    Deliberately strict rather than clever: comments are stripped, multiple
    statements are refused outright, and the first keyword must be SELECT/WITH.
    Both checks below run on the exact text that is then executed, so there is
    no second parser for a crafted string literal to disagree with.
    """
    stripped = _strip_comments(sql).strip().rstrip(";").strip()
    if not stripped:
        raise ValueError("empty query")

    if ";" in stripped:
        raise ValueError("multiple statements are not allowed")

    first = stripped.split(None, 1)[0].lower()
    if first not in {"select", "with"}:
        raise ValueError(f"only SELECT/WITH queries are allowed, got {first.upper()}")

    # Collapse every run of whitespace before the keyword scan. Matching on
    # " word " alone let a keyword through when it was delimited by a newline
    # or a tab instead of a space — which is how multi-line SQL is written.
    lowered = f" {_WHITESPACE.sub(' ', stripped.lower())} "
    for word in _FORBIDDEN:
        if f" {word} " in lowered:
            raise ValueError(f"disallowed keyword in read-only query: {word.upper()}")

    for match in _SYSTEM_FUNCTION.finditer(lowered):
        name = match.group(0)
        if name in _READ_ONLY_SYSTEM_FUNCTIONS or name.startswith(_READ_ONLY_SYSTEM_PREFIXES):
            continue
        raise ValueError(
            f"{name.upper()} is not on the read-only allowlist for system functions"
        )

    return stripped


def _strip_comments(sql: str) -> str:
    out: list[str] = []
    i, n = 0, len(sql)
    while i < n:
        if sql.startswith("--", i):
            i = sql.find("\n", i)
            if i == -1:
                break
        elif sql.startswith("/*", i):
            end = sql.find("*/", i + 2)
            i = n if end == -1 else end + 2
        else:
            out.append(sql[i])
            i += 1
    return "".join(out)
