"""CLI entry point for the console API.

    snow-gent-console            # serve on :8787
    snow-gent-console --reload   # development
    snow-gent-console --demo     # synthetic data, no Snowflake connection

The console reads exactly the same environment as the agent, from the same
files, so a working `make run-once` implies a working console. No second set of
credentials, no second config format.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

# Reuse the agent's env-file loader rather than writing a second one. It is
# private, but the alternative is two loaders that drift on precedence rules —
# and precedence is the part that actually bites (a stale build/agent.env
# quietly overriding .env would point the console at the wrong account).
from snow_gent.__main__ import _load_env_file

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_ENV_FILES = (REPO_ROOT / ".env", REPO_ROOT / "build" / "agent.env")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="snow-gent-console", description=__doc__)
    parser.add_argument("--host", default="127.0.0.1", help="bind address (default: loopback)")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--reload", action="store_true", help="reload on code changes")
    parser.add_argument(
        "--demo",
        action="store_true",
        help="serve synthetic data so the UI can be looked at without an account",
    )
    parser.add_argument("-v", "--verbose", action="store_true")
    parser.add_argument(
        "--env-file",
        action="append",
        type=Path,
        metavar="PATH",
        help="load KEY=VALUE settings from this file (repeatable). "
        "Defaults to the repo's .env then build/agent.env.",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)-24s %(message)s",
        stream=sys.stderr,
    )
    logging.getLogger("snowflake.connector").setLevel(logging.WARNING)

    if args.demo:
        logging.getLogger(__name__).warning(
            "DEMO MODE: every number on screen is synthetic; nothing connects to Snowflake"
        )
    else:
        for env_file in args.env_file or DEFAULT_ENV_FILES:
            count = _load_env_file(env_file)
            if count:
                logging.getLogger(__name__).info("loaded %d setting(s) from %s", count, env_file)

    import uvicorn

    uvicorn.run(
        "snow_gent_console.demo:build" if args.demo else "snow_gent_console.app:build",
        factory=True,
        host=args.host,
        port=args.port,
        reload=args.reload,
        log_level="debug" if args.verbose else "info",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
