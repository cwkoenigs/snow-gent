"""imon — render, verify, and fit layer rules for infra_monitor v2.

    python -m imon render              monitor.yml + catalog/ -> build/
    python -m imon verify              render, check, and print what will be built
    python -m imon classify [FILE|-]   classify DATABASE.SCHEMA names with the layer rules
    python -m imon preview [-c CONN]   snapshot the live views into build/preview.html

Only `preview` needs a Snowflake connection; it runs read-only queries through the
`snow` CLI.
"""

from __future__ import annotations

import argparse
import sys
import webbrowser
from pathlib import Path

from snow_core.templates import RenderError

from . import build as b
from . import config as conf
from . import preview as pv
from .layers import read_names, report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="imon", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", type=Path, help="monitor.yml (default: alongside imon/)")
    parser.add_argument("--out", type=Path, help="output directory (default: build/)")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("render", help="render build/ from monitor.yml and catalog/")
    sub.add_parser("verify", help="render, check, and summarise what will be built")
    cls = sub.add_parser("classify", help="classify DATABASE.SCHEMA names with the layer rules")
    cls.add_argument("source", nargs="?", default="-",
                     help="file of names, or `snow sql --format json` output (default: stdin)")
    pre = sub.add_parser("preview", help="snapshot the live views into build/preview.html")
    pre.add_argument("-c", "--connection", help="snow connection name (default: snow's default)")
    pre.add_argument("--open", action="store_true", help="open the page in a browser")
    args = parser.parse_args(argv)

    paths = b.Paths.default()
    if args.config:
        paths = b.Paths(args.config, paths.catalog, paths.templates, paths.out)
    if args.out:
        paths = b.Paths(paths.config, paths.catalog, paths.templates, args.out)

    try:
        if args.command == "classify":
            cfg = conf.load(paths.config)
            text = sys.stdin.read() if args.source == "-" else Path(args.source).read_text()
            print(report(read_names(text), cfg.rules))
            return 0

        result = b.render(paths, write=True)
        if args.command == "preview":
            page = pv.snapshot(result.dash, pv.snow_runner(args.connection),
                               {"connection": args.connection or "(default)"})
            target = paths.out / "preview.html"
            target.write_text(page, encoding="utf-8")
            print(f"wrote {target}")
            if args.open:
                webbrowser.open(target.resolve().as_uri())
            return 0
        if args.command == "verify":
            print(b.summary(result))
            print(f"\nwrote {paths.out}/sql/*.sql and {paths.out}/{b.DASH_FILE}; no problems found")
        else:
            print(f"rendered {len(result.sql)} SQL file(s) and {b.DASH_FILE} into {paths.out}")
        return 0
    except RenderError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
