"""CLI entry point.

    snow-gent render      # deployment.yml -> build/ (SQL, service spec, env)
    snow-gent serve       # the SPCS service loop
    snow-gent run-once    # one cycle, prints a JSON summary
    snow-gent reflect     # the learning pass
    snow-gent feedback    # record a human verdict on an episode
    snow-gent advise      # learn job sizing from query history; log recommendations
    snow-gent doctor      # verify connectivity, grants, Cortex, and email
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any

from .config import Config, ConfigError
from .db import Db, connect
from .reflect import Reflector
from .render import RenderError, render_all, unused_variables
from .runner import Runner
from .server import serve

# Loaded in order; the first file to define a key wins, and nothing overrides a
# variable already set in the real environment. So precedence is:
#   real env (SPCS service spec)  >  .env (local overrides)  >  build/agent.env
# .env is listed first precisely so a local override beats the rendered value.
DEFAULT_ENV_FILES = (Path(".env"), Path("build/agent.env"))


def _load_env_file(path: Path) -> int:
    """Minimal KEY=VALUE loader. Never overrides an already-set variable."""
    if not path.exists():
        return 0
    loaded = 0
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value
            loaded += 1
    return loaded


def _configure_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)-22s %(message)s",
        stream=sys.stderr,
    )
    # The connector logs every statement at INFO, which buries everything else.
    logging.getLogger("snowflake.connector").setLevel(logging.WARNING)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="snow-gent", description=__doc__)
    parser.add_argument("-v", "--verbose", action="store_true")
    parser.add_argument(
        "--env-file",
        action="append",
        type=Path,
        metavar="PATH",
        help="load KEY=VALUE settings from this file (repeatable). "
        "Defaults to .env then build/agent.env; never overrides a set variable.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_render = sub.add_parser(
        "render", help="render deployment.yml into build/ (SQL, service spec, env)"
    )
    p_render.add_argument("--vars", type=Path, default=Path("deployment.yml"))
    p_render.add_argument("--templates", type=Path, default=Path("sql"))
    p_render.add_argument("--out", type=Path, default=Path("build"))

    p_serve = sub.add_parser("serve", help="run the monitoring loop forever")
    p_serve.add_argument(
        "--reflect-every",
        type=int,
        default=0,
        metavar="N",
        help="run the learning pass every N cycles (0 = never; prefer a Snowflake task)",
    )

    sub.add_parser("run-once", help="run a single monitoring cycle and exit")

    p_reflect = sub.add_parser("reflect", help="run the learning pass and exit")
    p_reflect.add_argument("--hours", type=int, default=168, help="episode lookback")

    p_feedback = sub.add_parser("feedback", help="record a verdict on an episode")
    p_feedback.add_argument("episode_id")
    p_feedback.add_argument(
        "verdict", choices=["USEFUL", "NOISE", "MISSED", "WRONG_SEVERITY"]
    )
    p_feedback.add_argument("--note", default="", help="why — this is the useful part")

    p_advise = sub.add_parser(
        "advise",
        help="learn how jobs respond to warehouse size and log recommendations "
        "(never changes a warehouse)",
    )
    p_advise.add_argument(
        "--backfill-days",
        type=int,
        default=None,
        metavar="N",
        help="read N days of query history instead of the last week (use once, on first run)",
    )
    p_advise.add_argument(
        "--simulate",
        action="store_true",
        help="run the learner against a synthetic fleet and report how much it "
        "improves; needs no Snowflake connection",
    )

    sub.add_parser("doctor", help="check configuration and connectivity")

    args = parser.parse_args(argv)
    _configure_logging(args.verbose)

    # `render` is the one command that must work before any configuration
    # exists — it is what produces the configuration.
    if args.command == "render":
        return _render(args)

    # Likewise needs nothing: it exercises the learner against made-up jobs.
    if args.command == "advise" and args.simulate:
        from .advisor.simulator import simulate

        result = simulate()
        result.pop("excess_cost_by_round")
        print(json.dumps(result, indent=2))
        return 0

    for env_file in args.env_file or DEFAULT_ENV_FILES:
        count = _load_env_file(env_file)
        if count:
            logging.getLogger(__name__).info("loaded %d setting(s) from %s", count, env_file)

    try:
        cfg = Config.from_env()
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        print(
            "\nIf you have not rendered your deployment yet:  snow-gent render",
            file=sys.stderr,
        )
        return 2

    if args.command == "serve":
        serve(cfg, reflect_every_runs=args.reflect_every)
        return 0

    try:
        db = Db(connect(cfg))
    except Exception as exc:  # noqa: BLE001 - a stack trace helps nobody here
        print(f"could not connect to Snowflake: {exc}", file=sys.stderr)
        print(
            "\nLocal runs need credentials in .env (see .env.example). "
            "Inside SPCS they come from the mounted OAuth token.",
            file=sys.stderr,
        )
        return 2

    try:
        if args.command == "run-once":
            summary = Runner(db, cfg).run_once()
            print(json.dumps(summary, indent=2, default=str))
            return 1 if summary.get("error") else 0

        if args.command == "reflect":
            print(json.dumps(Reflector(db, cfg).run(args.hours), indent=2, default=str))
            return 0

        if args.command == "feedback":
            from .cortex import Cortex
            from .memory import Memory

            memory = Memory(db, cfg, Cortex(db, cfg.cortex_model, cfg.embed_model))
            feedback_id = memory.submit_feedback(
                args.episode_id, args.verdict, args.note
            )
            print(
                f"Recorded {feedback_id}. It is applied to the agent's lessons "
                "on the next reflection pass."
            )
            return 0

        if args.command == "advise":
            from .advisor.run import Advisor

            summary = Advisor(db, cfg).run(backfill_days=args.backfill_days)
            print(json.dumps(summary, indent=2, default=str))
            return 1 if summary.get("error") else 0

        if args.command == "doctor":
            return _doctor(db, cfg)
    finally:
        db.close()

    return 0


def _render(args: Any) -> int:
    try:
        written, values = render_all(args.vars, args.templates, args.out)
    except RenderError as exc:
        print(f"render error: {exc}", file=sys.stderr)
        return 2

    for path in written:
        print(f"  {path}")

    unused = unused_variables(args.templates, args.vars)
    if unused:
        # Not fatal — a variable can be legitimately unused while you are
        # mid-edit — but it is nearly always a typo or dead config.
        print(f"\nwarning: defined but never referenced: {', '.join(unused)}", file=sys.stderr)

    print(f"\nRendered {len(written)} file(s) from {args.vars}.")
    print(f"  Apply SQL   : make sql   (or: snow sql -f {args.out}/sql/00_*.sql, in order)")
    print(f"  Push image  : make push REPO={values['service.registry_url']}")
    return 0


def _doctor(db: Db, cfg: Config) -> int:
    """Verify every dependency now, rather than discovering it during an incident."""
    checks: list[tuple[str, bool, str]] = []

    def check(name: str, fn: Any) -> None:
        try:
            checks.append((name, True, str(fn())))
        except Exception as exc:  # noqa: BLE001 - reporting failures is the point
            checks.append((name, False, f"{type(exc).__name__}: {exc}"))

    def identity() -> str:
        return db.scalar(
            "SELECT CURRENT_ACCOUNT() || ' / ' || CURRENT_USER() || ' / ' || CURRENT_ROLE()"
        )

    def state_schema() -> str:
        lessons = db.scalar(f"SELECT COUNT(*) FROM {cfg.table('LESSONS')}")
        episodes = db.scalar(f"SELECT COUNT(*) FROM {cfg.table('EPISODES')}")
        return f"{lessons} lessons, {episodes} episodes"

    def cortex_complete() -> str:
        reply = db.scalar(
            "SELECT SNOWFLAKE.CORTEX.COMPLETE(%(m)s, 'Reply with the single word OK.')",
            {"m": cfg.cortex_model},
        )
        return (reply or "<empty>")[:80]

    def cortex_embed() -> str:
        dims = db.scalar(
            "SELECT VECTOR_DIMS(SNOWFLAKE.CORTEX.EMBED_TEXT_768(%(m)s, %(t)s))",
            {"m": cfg.embed_model, "t": "connectivity probe"},
        )
        return f"{dims} dimensions"

    def event_table() -> str:
        count = db.scalar(
            f"SELECT COUNT(*) FROM {cfg.event_table} "
            "WHERE TIMESTAMP > DATEADD('hour', -24, SYSDATE())"
        )
        return f"{count} records in the last 24h"

    def query_history() -> str:
        count = db.scalar(
            "SELECT COUNT(*) FROM TABLE(INFORMATION_SCHEMA.QUERY_HISTORY("
            "END_TIME_RANGE_START => DATEADD('hour', -1, CURRENT_TIMESTAMP()), "
            "RESULT_LIMIT => 100))"
        )
        return f"{count} queries visible in the last hour"

    def task_history() -> str:
        count = db.scalar(
            "SELECT COUNT(*) FROM TABLE(INFORMATION_SCHEMA.TASK_HISTORY("
            "SCHEDULED_TIME_RANGE_START => DATEADD('hour', -24, CURRENT_TIMESTAMP()), "
            "RESULT_LIMIT => 100))"
        )
        return f"{count} task runs visible in the last 24h"

    def notification() -> str:
        rows = db.query(f"SHOW INTEGRATIONS LIKE '{cfg.notification_integration}'")
        if not rows:
            raise RuntimeError(
                f"integration {cfg.notification_integration} not found or not granted"
            )
        return "visible (delivery not exercised — see the test CALL in sql/03)"

    check("connection", identity)
    check("warehouse", lambda: db.scalar("SELECT CURRENT_WAREHOUSE()"))
    check("agent state schema", state_schema)
    check(f"cortex complete [{cfg.cortex_model}]", cortex_complete)
    check(f"cortex embed [{cfg.embed_model}]", cortex_embed)
    if "event_table" in cfg.sources:
        check(f"event table [{cfg.event_table}]", event_table)
    if "query_history" in cfg.sources:
        check("query history access", query_history)
    if "task_history" in cfg.sources:
        check("task history access", task_history)
    check("notification integration", notification)

    width = max(len(name) for name, _, _ in checks)
    failed = sum(1 for _, ok, _ in checks if not ok)
    for name, ok, detail in checks:
        print(f"[{'PASS' if ok else 'FAIL'}] {name.ljust(width)}  {detail}")

    print()
    print(f"{failed} check(s) failed." if failed else "All checks passed.")
    if cfg.dry_run:
        print("Note: SNOW_GENT_DRY_RUN is true — no email will be sent.")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
