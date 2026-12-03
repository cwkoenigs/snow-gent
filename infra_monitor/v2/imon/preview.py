"""A local, read-only snapshot of the dashboard: run every datasource, write one HTML page.

Snowsight is the real dashboard; this is for seeing it from the terminal you are
already in. It runs exactly the SQL in the rendered .dash, so a tile that is
wrong here is wrong there too.

Two rules carried over from the rest of the repo:

- **One datasource cannot take down the page.** A failed query becomes an error
  inside its own tile; every other tile still renders.
- **Account data is untrusted text.** Object names, error messages and query
  results are written into HTML, so every value is escaped, and the JSON handed
  to the chart script has `</` escaped so a value cannot close the <script> tag.

The page is written under build/ (gitignored): it contains user names and MFA
status, which do not belong in a commit or a shared link by accident.
"""

from __future__ import annotations

import html
import json
import subprocess
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any

from snow_core.templates import render_text

from .dashboard import CATEGORICAL, ORDINAL

Runner = Callable[[str], list[dict[str, Any]]]
PAGE = Path(__file__).with_name("preview_page.html")
MAX_TABLE_ROWS = 200

# Dark steps of the same palette (dataviz reference instance), keyed by the light
# value the spec carries, so the dark theme is chosen steps, not an inversion.
# The ordinal ramp flips its anchor: the step nearest the surface stays the
# "near zero" end in both modes. Validated with validate_palette.js --ordinal.
DARK_STEPS = dict(zip(CATEGORICAL, ("#338ced", "#e76624", "#00a888", "#d28e05",
                                    "#e24d8b", "#0aac23", "#9887ef", "#eb6263"), strict=True))
DARK_STEPS.update(zip(ORDINAL, ("#1757ac", "#257de0", "#6aabf1", "#b6d5f8"), strict=True))


class QueryError(RuntimeError):
    pass


def snow_runner(connection: str | None) -> Runner:
    """Run SQL through the Snowflake CLI, which already holds the credentials."""

    def run(sql: str) -> list[dict[str, Any]]:
        cmd = ["snow", "sql", "--format", "json", "-q", sql]
        if connection:
            cmd[2:2] = ["-c", connection]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        if proc.returncode != 0:
            lines = (proc.stderr or proc.stdout).strip().splitlines()
            raise QueryError(lines[-1] if lines else f"snow exited {proc.returncode}")
        return json.loads(proc.stdout or "[]")

    return run


def coerce_numbers(rows: list[dict[str, Any]], ds: dict[str, Any]) -> list[dict[str, Any]]:
    """Turn NUMBER columns back into numbers.

    `snow --format json` returns fixed-point decimals as strings ('3.255473621').
    Handed to a chart as-is, a sum of strings concatenates instead of adding, and
    the credits chart would be silently wrong. The datasource declares which
    columns are NUMBER, so convert exactly those.
    """
    numeric = {c["name"] for c in ds["columns"] if c["type"] == "NUMBER"}
    for row in rows:
        for key in numeric & row.keys():
            value = row[key]
            if isinstance(value, str):
                try:
                    number = float(value)
                except ValueError:
                    continue
                row[key] = int(number) if "." not in value and number.is_integer() else number
    return rows


def fetch(dash: dict[str, Any], run: Runner, workers: int = 6) -> dict[str, Any]:
    """datasource id -> rows, or the exception that query raised."""

    def one(ds_id: str) -> tuple[str, Any]:
        ds = dash["datasources"][ds_id]
        try:
            return ds_id, coerce_numbers(run(ds["sql"]), ds)
        except Exception as exc:  # noqa: BLE001 - contained per tile, by design
            return ds_id, exc

    with ThreadPoolExecutor(max_workers=workers) as pool:
        return dict(pool.map(one, dash["datasources"]))


# --------------------------------------------------------------------------
# HTML
# --------------------------------------------------------------------------


def _cell(value: Any) -> str:
    if value is None:
        return '<span class="null">—</span>'
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return html.escape(f"{value:,.2f}")
    if isinstance(value, int):
        return html.escape(f"{value:,}")
    return html.escape(str(value))


def _table(rows: list[dict[str, Any]], columns: list[str]) -> str:
    if not rows:
        return '<p class="empty">No rows.</p>'
    shown = rows[:MAX_TABLE_ROWS]
    head = "".join(f"<th>{html.escape(c)}</th>" for c in columns)
    body = "".join(
        "<tr>" + "".join(f"<td>{_cell(r.get(c))}</td>" for c in columns) + "</tr>"
        for r in shown
    )
    more = (f'<p class="note">Showing {len(shown)} of {len(rows)} rows.</p>'
            if len(rows) > len(shown) else "")
    table = f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"
    return f'<div class="scroll">{table}</div>{more}'


def _scorecard_value(rows: list[dict[str, Any]]) -> str:
    value = rows[0].get("CURRENT_VALUE") if rows else None
    return _cell(value)


def _tile(tile: dict[str, Any], dash: dict[str, Any], results: dict[str, Any],
          charts: list[dict[str, Any]]) -> str:
    ds_id = tile["datasources"][0]
    result = results.get(ds_id)
    columns = [c["name"] for c in dash["datasources"][ds_id]["columns"]]
    title = html.escape(tile.get("title", tile["tile_id"]))
    desc = (f'<p class="desc">{html.escape(tile["description"])}</p>'
            if tile.get("description") else "")
    spec = tile.get("spec", {})
    is_scorecard = spec.get("usermeta", {}).get("snowflake", {}).get("chartType") == "scorecard"

    if isinstance(result, Exception):
        body = (f'<p class="error" role="alert"><span aria-hidden="true">⚠</span> '
                f"Query failed: {html.escape(str(result))}</p>")
    elif is_scorecard:
        body = f'<p class="stat">{_scorecard_value(result)}</p>'
    elif tile["type"] == "chart":
        chart_id = f"chart-{len(charts)}"
        charts.append({"id": chart_id, "spec": spec, "rows": result})
        body = (f'<div class="chart" id="{chart_id}" role="img" aria-label="{title}"></div>'
                f"<details><summary>Show data</summary>{_table(result, columns)}</details>")
    else:
        body = _table(result, columns)
    kind = "stat-tile" if is_scorecard else "tile"
    return f'<section class="{kind}"><h3>{title}</h3>{desc}{body}</section>'


def render_html(dash: dict[str, Any], results: dict[str, Any], meta: dict[str, str]) -> str:
    charts: list[dict[str, Any]] = []
    tabs_nav, panels = [], []
    for i, tab in enumerate(dash["tabs"]):
        positions = dash["layout"][tab["tab_id"]]["positions"]
        selected = "true" if i == 0 else "false"
        tabs_nav.append(
            f'<button role="tab" aria-selected="{selected}" data-tab="{i}">'
            f"{html.escape(tab['title'])}</button>")
        tiles = []
        for tile in tab["tiles"]:
            p = positions[tile["tile_id"]]
            style = (f"grid-column:{p['x'] + 1}/span {p['w']};"
                     f"grid-row:{p['y'] + 1}/span {p['h']}")
            tiles.append(f'<div class="cell" style="{style}">'
                         f"{_tile(tile, dash, results, charts)}</div>")
        hidden = "" if i == 0 else " hidden"
        panels.append(f'<div class="grid" role="tabpanel" data-panel="{i}"{hidden}>'
                      f"{''.join(tiles)}</div>")

    failed = sum(isinstance(r, Exception) for r in results.values())
    status = (f'<span class="warn"><span aria-hidden="true">⚠</span> {failed} quer'
              f'{"y" if failed == 1 else "ies"} failed</span>' if failed else "")
    payload = json.dumps({"charts": charts, "dark": DARK_STEPS}, default=str)
    payload = payload.replace("</", "<\\/")  # a value must not be able to close the tag
    title = html.escape(dash["title"])
    meta_line = " · ".join(html.escape(f"{k} {v}") for k, v in meta.items())

    # Filled by the repo's own engine: one pass, so a value that happens to
    # contain "<% x %>" is never expanded, and a missing slot is an error.
    return render_text(PAGE.read_text(encoding="utf-8"), {
        "title": title, "meta": meta_line, "status": status, "tabs": "".join(tabs_nav),
        "panels": "".join(panels), "payload": payload,
        "categorical": ", ".join(f'"{c}"' for c in CATEGORICAL),
    }, str(PAGE))


def snapshot(dash: dict[str, Any], run: Runner, meta: dict[str, str] | None = None) -> str:
    meta = {"snapshot": datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %Z"),
            **(meta or {})}
    return render_html(dash, fetch(dash, run), meta)
