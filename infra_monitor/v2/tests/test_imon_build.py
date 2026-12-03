"""Render, then read: the output checks that catch what the renderer cannot."""

import json
import re

import pytest
from helpers import default_raw, paths_for

from imon import build


@pytest.fixture
def shipped(tmp_path):
    return build.render(paths_for(tmp_path), write=False)


def test_shipped_build_has_no_problems(shipped):
    assert build.problems(shipped) == []


def test_render_writes_sql_and_dashboard(tmp_path):
    paths = paths_for(tmp_path)
    build.render(paths, write=True)
    names = sorted(p.name for p in (paths.out / "sql").iterdir())
    assert names == ["00_schema.sql", "10_setup_procedure.sql", "20_build.sql", "30_schedule.sql"]
    dash = json.loads((paths.out / build.DASH_FILE).read_text())
    assert dash["title"] == "Snowflake Infrastructure Monitor"


def test_nothing_points_at_a_hardcoded_path_or_name(tmp_path):
    raw = default_raw()
    raw["monitor"].update(database="OPS_MON", schema="LIVE")
    result = build.render(paths_for(tmp_path, raw), write=False)
    everything = "\n".join(result.sql.values()) + json.dumps(result.dash)
    assert "/workspace" not in everything
    assert "INFRA_MONITOR" not in everything
    assert "OPS_MON.LIVE.V_OBJECT_INVENTORY" in everything


def test_dashboard_reading_an_unknown_view_is_a_problem(shipped):
    shipped.dash["datasources"]["ds-roles"]["sql"] += " JOIN INFRA_MONITOR.CORE.V_TASK_RUNS_7D t"
    assert any("V_TASK_RUNS_7D" in p for p in build.problems(shipped))


def test_tile_with_unknown_datasource_is_a_problem(shipped):
    shipped.dash["tabs"][0]["tiles"][0]["datasources"] = ["ds-nope"]
    found = build.problems(shipped)
    assert any("unknown datasource ds-nope" in p for p in found)
    assert any("ds-kpi-objects is used by no tile" in p for p in found)


def test_unused_config_is_a_problem(tmp_path):
    raw = default_raw()
    raw["windows"]["login_days"] = 14  # declared, read by nothing
    found = build.problems(build.render(paths_for(tmp_path, raw), write=False))
    assert found == ["monitor.yml: windows.login_days is declared but nothing reads it"]


def test_render_refuses_to_write_when_there_are_problems(tmp_path):
    raw = default_raw()
    raw["windows"]["login_days"] = 14
    paths = paths_for(tmp_path, raw)
    with pytest.raises(build.conf.RenderError, match="refusing to write"):
        build.render(paths, write=True)
    assert not paths.out.exists()


def test_kpis_are_independent_single_queries(shipped):
    # v1's union-of-four ran every KPI query for every tile; one failure blanked all four.
    for ds_id, ds in shipped.dash["datasources"].items():
        if ds_id.startswith("ds-kpi-"):
            assert "UNION" not in ds["sql"].upper()
            assert [c["name"] for c in ds["columns"]] == ["CURRENT_VALUE"]


def test_titles_follow_the_configured_windows(tmp_path):
    raw = default_raw()
    raw["windows"]["task_days"] = 5
    raw["freshness"]["aging_days"] = 45
    dash = json.dumps(build.render(paths_for(tmp_path, raw), write=False).dash)
    assert "Task failures (5d)" in dash
    assert "Stale pipeline tables (>45d unchanged)" in dash


def test_cleanup_tile_fails_closed_without_usage_evidence(shipped):
    # Rows only when V_OBJECT_USAGE has any data. Gating on the source it landed
    # on is not enough: this account's ACCESS_HISTORY is readable and empty, so
    # the view is "ACCOUNT_USAGE" and every table would still read as unread.
    # Matching the whole condition, not its words: `AND NOT EXISTS (...)` has the
    # same words and inverts it.
    sql = " ".join(shipped.dash["datasources"]["ds-unused"]["sql"].split())
    assert re.search(r"\bAND EXISTS \( SELECT 1 FROM INFRA_MONITOR\.CORE\.V_OBJECT_USAGE \)", sql)
    assert "NOT EXISTS" not in sql


def test_mfa_risk_is_about_passwords_and_fails_closed(shipped):
    # Snowflake MFA protects password sign-in. An SSO-only admin is not "without
    # MFA"; an admin whose HAS_PASSWORD is unknown must still be counted.
    for ds_id in ("ds-kpi-nomfa", "ds-users"):
        sql = " ".join(shipped.dash["datasources"][ds_id]["sql"].split())
        assert "COALESCE(HAS_PASSWORD, TRUE) AND NOT COALESCE(HAS_MFA, FALSE)" in sql, ds_id


def test_build_status_is_limited_to_the_current_catalog(shipped):
    proc = next(t for p, t in shipped.sql.items() if p.name == "10_setup_procedure.sql")
    line = next(ln for ln in proc.splitlines() if "WHERE VIEW_NAME IN (" in ln)
    assert "'V_OBJECT_INVENTORY_BASE'" in line and "'V_ROLE_GRANTS'" in line
    assert "V_TASK_RUNS_7D" not in line
