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
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import snowflake.connector

from .config import Config

log = logging.getLogger(__name__)

SPCS_TOKEN_PATH = Path("/snowflake/session/token")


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


def connect(cfg: Config) -> snowflake.connector.SnowflakeConnection:
    """Open a connection using whichever credential path is available."""
    base: dict[str, Any] = {
        "database": cfg.database,
        "schema": cfg.schema,
        "warehouse": cfg.warehouse,
        "client_session_keep_alive": True,
        "application": "snow_gent",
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

    `query_readonly` is what backs the agent's SQL tool. It refuses anything
    that is not a single SELECT/WITH statement, so a prompt-injected log line
    cannot talk the model into mutating anything.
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

    def scalar(self, sql: str, params: Sequence[Any] | dict[str, Any] | None = None) -> Any:
        with self.conn.cursor() as cur:
            cur.execute(sql, params)
            row = cur.fetchone()
            return row[0] if row else None

    def query_readonly(self, sql: str, limit: int = 200) -> list[dict]:
        """Run a model-authored query after validating it is read-only."""
        cleaned = _assert_single_select(sql)
        if " limit " not in cleaned.lower():
            cleaned = f"{cleaned.rstrip(';')}\nLIMIT {limit}"
        return self.query(cleaned)

    def close(self) -> None:
        try:
            self.conn.close()
        except Exception:  # noqa: BLE001 - closing must never mask a real error
            log.debug("error closing connection", exc_info=True)


_FORBIDDEN = (
    "insert", "update", "delete", "merge", "truncate", "drop", "create", "alter",
    "grant", "revoke", "call", "execute", "copy", "put", "get", "remove", "undrop",
    "unset", "set", "use", "begin", "commit", "rollback",
)


def _assert_single_select(sql: str) -> str:
    """Reject anything that is not one read-only statement.

    Deliberately strict rather than clever: comments are stripped, multiple
    statements are refused outright, and the first keyword must be SELECT/WITH.
    """
    stripped = _strip_comments(sql).strip().rstrip(";").strip()
    if not stripped:
        raise ValueError("empty query")

    if ";" in stripped:
        raise ValueError("multiple statements are not allowed")

    first = stripped.split(None, 1)[0].lower()
    if first not in {"select", "with"}:
        raise ValueError(f"only SELECT/WITH queries are allowed, got {first.upper()}")

    lowered = f" {stripped.lower()} "
    for word in _FORBIDDEN:
        if f" {word} " in lowered:
            raise ValueError(f"disallowed keyword in read-only query: {word.upper()}")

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
