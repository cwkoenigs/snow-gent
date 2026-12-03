"""Render everything from one config, then check the result before trusting it.

`render` writes build/; `problems` is the "render, then read" step from the
configure-deployment skill, made mechanical: the renderer catches unknown
tokens, but only reading the output catches a dashboard tile pointed at a view
that no longer exists, or config that no longer does anything.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from snow_core.templates import render_templates, sql_literal, unrendered_tokens

from . import catalog as cat
from . import config as conf
from . import dashboard

ROOT = Path(__file__).resolve().parent.parent
DASH_FILE = "infra_monitor.dash"


@dataclass(frozen=True)
class Paths:
    config: Path
    catalog: Path
    templates: Path
    out: Path

    @classmethod
    def default(cls, root: Path = ROOT) -> Paths:
        return cls(root / "monitor.yml", root / "catalog", root / "sql", root / "build")


@dataclass
class Build:
    config: conf.Config
    views: list[cat.ViewSpec]
    candidates: list[cat.Candidate]
    sql: dict[Path, str]  # output path relative to build/sql -> text
    dash: dict[str, Any]


def render(paths: Paths, write: bool = True) -> Build:
    cfg = conf.load(paths.config)
    views = cat.load_catalog(paths.catalog)
    candidates = cat.compile_catalog(views, cfg.values)

    values = cfg.values
    values["catalog.candidates_values"] = cat.candidates_values_sql(candidates)
    values["catalog.view_names_sql"] = ", ".join(sql_literal(v.name) for v in views)

    sql = render_templates(paths.templates, values)
    dash = dashboard.build(values)
    result = Build(cfg, views, candidates, sql, dash)

    if write:
        # Checked before writing: a build/ that exists is a build/ someone applies.
        found = problems(result)
        if found:
            raise conf.RenderError("refusing to write build/:\n  - " + "\n  - ".join(found))
        for rel, text in sql.items():
            target = paths.out / "sql" / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        (paths.out / DASH_FILE).write_text(
            json.dumps(dash, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    return result


def dashboard_view_refs(dash: dict[str, Any], fqn: str) -> dict[str, set[str]]:
    """Datasource id -> the monitor views its SQL reads."""
    pattern = re.compile(re.escape(fqn) + r"\.(V_[A-Z0-9_]+)\b")
    return {ds_id: set(pattern.findall(ds["sql"])) for ds_id, ds in dash["datasources"].items()}


def problems(build: Build) -> list[str]:
    out: list[str] = []
    values = build.config.values
    fqn = values["monitor.fqn"]

    for rel, text in build.sql.items():
        left = unrendered_tokens(text)
        if left:
            out.append(f"build/sql/{rel}: unrendered token(s) {left}")
    dash_text = json.dumps(build.dash)
    if unrendered_tokens(dash_text):
        out.append(f"{DASH_FILE}: unrendered token(s)")

    # Every view the dashboard reads must be one SETUP() builds.
    known = {v.name for v in build.views} | set(cat.DERIVED_VIEWS)
    for ds_id, refs in dashboard_view_refs(build.dash, fqn).items():
        if not refs:
            out.append(f"{DASH_FILE}: {ds_id} reads no {fqn} view")
        for ref in sorted(refs - known):
            out.append(f"{DASH_FILE}: {ds_id} reads {ref}, which the catalog does not build")

    procedure = next((t for r, t in build.sql.items() if "PROCEDURE" in t and "SETUP()" in t), "")
    for derived in cat.DERIVED_VIEWS:
        if f"CREATE OR REPLACE VIEW {fqn}.{derived} " not in procedure:
            out.append(f"SETUP() does not build {derived}, which the catalog says it does")

    # Tiles, datasources and layout agree.
    tiles = [tile for tab in build.dash["tabs"] for tile in tab["tiles"]]
    used = {ds for tile in tiles for ds in tile["datasources"]}
    for tile in tiles:
        for ds in tile["datasources"]:
            if ds not in build.dash["datasources"]:
                out.append(f"{DASH_FILE}: tile {tile['tile_id']} uses unknown datasource {ds}")
        spec = tile.get("spec", {})
        current = (spec.get("usermeta", {}).get("snowflake", {})
                   .get("scorecardConfig", {}).get("currentColumn"))
        if current:
            cols = {c["name"] for d in tile["datasources"]
                    for c in build.dash["datasources"].get(d, {}).get("columns", [])}
            if current not in cols:
                out.append(f"{DASH_FILE}: scorecard {tile['tile_id']} shows {current}, "
                           "which its datasource does not return")
    for ds in sorted(set(build.dash["datasources"]) - used):
        out.append(f"{DASH_FILE}: datasource {ds} is used by no tile")
    for tab in build.dash["tabs"]:
        positions = build.dash["layout"].get(tab["tab_id"], {}).get("positions", {})
        for tile in tab["tiles"]:
            if tile["tile_id"] not in positions:
                out.append(f"{DASH_FILE}: tile {tile['tile_id']} has no position")
    defaults = [t for t, lay in build.dash["layout"].items() if lay.get("meta", {}).get("default")]
    if len(defaults) != 1:
        out.append(f"{DASH_FILE}: expected exactly one default tab, found {defaults}")

    # Declared but never read: a typo, or config that no longer does anything.
    for key in sorted(build.config.raw_keys - values.used):
        out.append(f"monitor.yml: {key} is declared but nothing reads it")
    return out


def summary(build: Build) -> str:
    """What will be built, for a human to read before applying it."""
    v = build.config.values
    schedule = (f"daily, {v['schedule.cron']} on {v['schedule.warehouse']}"
                if v["schedule.enabled"] else "off (schedule.enabled: false)")
    lines = [
        f"monitor     {v['monitor.fqn']}",
        f"schedule    {schedule}",
        f"layers      {len(build.config.rules)} rules, including the self rule "
        f"{build.config.rules[0].pattern} -> {build.config.rules[0].layer}",
        "",
        f"views ({len(build.views)}), best source first; STUB is generated from the columns:",
    ]
    by_view: dict[str, list[cat.Candidate]] = {}
    for cand in build.candidates:
        by_view.setdefault(cand.view, []).append(cand)
    for view in build.views:
        chain = []
        for cand in by_view[view.name]:
            label = cand.source
            if cand.window_days is not None:
                configured = int(v[view.window]) if view.window else None
                label += f" {cand.window_days}d"
                if configured is not None and cand.window_days < configured:
                    label += f" (clamped from {configured}d)"
            chain.append(label)
        lines.append(f"  {view.order:>3} {view.name:<27} {' -> '.join(chain)}")
    tiles = sum(len(t["tiles"]) for t in build.dash["tabs"])
    lines += [
        "",
        f"dashboard   {build.dash['title']!r}: {len(build.dash['tabs'])} tabs, {tiles} tiles, "
        f"{len(build.dash['datasources'])} datasources",
    ]
    return "\n".join(lines)
