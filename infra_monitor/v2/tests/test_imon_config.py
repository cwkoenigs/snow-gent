"""monitor.yml validation: refuse values that would render SQL that runs and is wrong."""

import pytest
from helpers import default_raw, paths_for

from imon import build
from imon.config import load
from snow_core.templates import RenderError


def _load(tmp_path, mutate):
    raw = default_raw()
    mutate(raw)
    return load(paths_for(tmp_path, raw).config)


def test_shipped_config_loads(tmp_path):
    cfg = _load(tmp_path, lambda r: None)
    assert cfg.values["monitor.fqn"] == "INFRA_MONITOR.CORE"


@pytest.mark.parametrize("value", ["infra_monitor", "INFRA-MONITOR", "INFRA$MON", "1DB", ""])
def test_database_must_be_an_uppercase_identifier(tmp_path, value):
    # Lowercase renders valid SQL that matches nothing in INFORMATION_SCHEMA;
    # `$` would be an anchor inside the self rule's regex.
    with pytest.raises(RenderError, match="monitor.database"):
        _load(tmp_path, lambda r: r["monitor"].update(database=value))


def test_admin_role_must_be_an_identifier(tmp_path):
    with pytest.raises(RenderError, match="admin_roles"):
        _load(tmp_path, lambda r: r["security"].update(admin_roles=["SYSADMIN", "x'); DROP"]))


def test_title_must_be_one_line(tmp_path):
    with pytest.raises(RenderError, match="single line"):
        _load(tmp_path, lambda r: r["dashboard"].update(title="Monitor\nINJECTED"))


def test_freshness_bands_must_increase(tmp_path):
    with pytest.raises(RenderError, match="freshness must increase"):
        _load(tmp_path, lambda r: r["freshness"].update(recent_days=40))


@pytest.mark.parametrize("value", [0, -5, "30", True])
def test_windows_must_be_positive_ints(tmp_path, value):
    with pytest.raises(RenderError, match="windows.cost_days"):
        _load(tmp_path, lambda r: r["windows"].update(cost_days=value))


def test_cron_cannot_break_out_of_its_quotes(tmp_path):
    with pytest.raises(RenderError, match="schedule.cron"):
        _load(tmp_path, lambda r: r["schedule"].update(cron="0 6 * * * UTC'; DROP"))


def test_layer_rules_duplicate_priority_rejected(tmp_path):
    def dup(raw):
        raw["layers"]["rules"][1]["priority"] = raw["layers"]["rules"][0]["priority"]
    with pytest.raises(RenderError, match="used twice"):
        _load(tmp_path, dup)


def test_layer_rules_invalid_regex_rejected(tmp_path):
    with pytest.raises(RenderError, match="invalid regex"):
        _load(tmp_path, lambda r: r["layers"]["rules"][0].update(pattern="(unclosed"))


@pytest.mark.parametrize("layer", ["9-UNCLASSIFIED", "curated", "CURATED"])
def test_layer_names_are_checked(tmp_path, layer):
    with pytest.raises(RenderError, match="layer"):
        _load(tmp_path, lambda r: r["layers"]["rules"][0].update(layer=layer))


def test_self_rule_follows_the_database_name(tmp_path):
    cfg = _load(tmp_path, lambda r: r["monitor"].update(database="OPS_MONITOR"))
    first = cfg.rules[0]
    assert (first.priority, first.pattern, first.layer) == (0, "^OPS_MONITOR[.].*", "6-OPS")


def test_schedule_disabled_renders_commented(tmp_path):
    sql = build.render(paths_for(tmp_path), write=False).sql
    schedule = next(t for p, t in sql.items() if p.name == "30_schedule.sql")
    assert "-- CREATE OR REPLACE TASK INFRA_MONITOR.CORE.REBUILD_DAILY" in schedule
    assert "\nSELECT 'schedule.enabled is false" in schedule


def test_schedule_enabled_renders_live(tmp_path):
    raw = default_raw()
    raw["schedule"].update(enabled=True, warehouse="MONITOR_WH")
    schedule = next(t for p, t in build.render(paths_for(tmp_path, raw), write=False).sql.items()
                    if p.name == "30_schedule.sql")
    assert "\nCREATE OR REPLACE TASK INFRA_MONITOR.CORE.REBUILD_DAILY" in schedule
    assert "WAREHOUSE = MONITOR_WH" in schedule
    assert "-- SELECT 'schedule.enabled is false" in schedule
