"""CLI entry point.

    snow-advisor render      # advisor/advisor.yml -> advisor/build/ (SQL + env)
    snow-advisor run         # read query history, learn, log recommendations
    snow-advisor simulate    # check the learner on a synthetic fleet; no connection
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from snow_core.env import ConfigError, load_env_file
from snow_core.templates import RenderError

from .deploy import DEFAULT_OUT, DEFAULT_TEMPLATES, DEFAULT_VARS, render_all

# First file to define a key wins, and nothing overrides the real environment:
#   real env (a job's spec)  >  .env (credentials, local overrides)  >  rendered
DEFAULT_ENV_FILES = (Path(".env"), DEFAULT_OUT / "advisor.env")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="snow-advisor", description=__doc__)
    parser.add_argument("-v", "--verbose", action="store_true")
    parser.add_argument(
        "--env-file", action="append", type=Path, metavar="PATH",
        help="load KEY=VALUE settings from this file (repeatable). Defaults to "
        ".env then advisor/build/advisor.env; never overrides a set variable.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_render = sub.add_parser("render", help="render advisor.yml into advisor/build/")
    p_render.add_argument("--vars", type=Path, default=DEFAULT_VARS)
    p_render.add_argument("--templates", type=Path, default=DEFAULT_TEMPLATES)
    p_render.add_argument("--out", type=Path, default=DEFAULT_OUT)

    p_run = sub.add_parser(
        "run", help="learn job sizing and log recommendations (never changes a warehouse)"
    )
    p_run.add_argument(
        "--backfill-days", type=int, default=None, metavar="N",
        help="read N days of query history instead of the last week (use once, on first run)",
    )

    sub.add_parser(
        "simulate",
        help="run the learner against a synthetic fleet and report how much it improves",
    )

    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)-22s %(message)s",
        stream=sys.stderr,
    )
    logging.getLogger("snowflake.connector").setLevel(logging.WARNING)

    if args.command == "render":
        try:
            written, _ = render_all(args.vars, args.templates, args.out)
        except RenderError as exc:
            print(f"render error: {exc}", file=sys.stderr)
            return 2
        for path in written:
            print(f"  {path}")
        print(f"\nRendered {len(written)} file(s) from {args.vars}.")
        return 0

    if args.command == "simulate":
        from .simulator import simulate

        result = simulate()
        result.pop("excess_cost_by_round")
        print(json.dumps(result, indent=2))
        return 0

    for env_file in args.env_file or DEFAULT_ENV_FILES:
        count = load_env_file(env_file)
        if count:
            logging.getLogger(__name__).info("loaded %d setting(s) from %s", count, env_file)

    # Imported late: `render` and `simulate` must work with no connector installed.
    from snow_core.db import Db, connect

    from .config import AdvisorConfig
    from .run import Advisor

    try:
        cfg = AdvisorConfig.from_env()
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2

    try:
        db = Db(connect(cfg))
    except Exception as exc:  # noqa: BLE001 - a stack trace helps nobody here
        print(f"could not connect to Snowflake: {exc}", file=sys.stderr)
        return 2

    try:
        summary = Advisor(db, cfg).run(backfill_days=args.backfill_days)
        print(json.dumps(summary, indent=2, default=str))
        return 1 if summary.get("error") else 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
