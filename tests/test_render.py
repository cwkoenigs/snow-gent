"""Rendering is the single point where a typo becomes production SQL.

These tests cover the shipped templates end-to-end plus the specific mistakes
that are silent and expensive: an unrendered token reaching a deployment, a
mixed-case registry path, and an embedding model that disagrees between the DDL
and the running agent.
"""

from pathlib import Path

import pytest
import yaml

from snow_gent.render import (
    ENV_MAP,
    RenderError,
    load_vars,
    render_all,
    render_env,
    render_text,
    unused_variables,
)

REPO = Path(__file__).resolve().parents[1]
VARS = REPO / "deployment.yml"
TEMPLATES = REPO / "sql"


@pytest.fixture
def values():
    return load_vars(VARS)


# -- substitution -----------------------------------------------------------


def test_substitutes_dotted_paths(values):
    assert render_text("role=<% agent.role %>", values) == "role=SNOW_GENT_ROLE"


def test_tolerates_whitespace_in_token(values):
    assert render_text("<%agent.role%>", values) == render_text("<%  agent.role  %>", values)


def test_unknown_variable_is_a_hard_error(values):
    with pytest.raises(RenderError, match="unknown template variable"):
        render_text("<% agent.databse %>", values)  # typo


def test_dollar_delimiters_survive(values):
    """SQL procedure bodies use $$. A templating scheme that mangles them is unusable."""
    body = "CREATE PROCEDURE P() AS\n$$\nBEGIN RETURN '<% agent.role %>'; END;\n$$;"
    out = render_text(body, values)
    assert out.count("$$") == 2
    assert "SNOW_GENT_ROLE" in out


def test_connector_bind_syntax_survives(values):
    """%(name)s is the connector's bind syntax and must pass through untouched."""
    assert render_text("WHERE X = %(fp)s", values) == "WHERE X = %(fp)s"


# -- derived values ---------------------------------------------------------


def test_fqn_is_derived(values):
    assert values["agent.fqn"] == "OBSERVABILITY.SNOW_GENT"


def test_event_table_is_derived(values):
    assert values["telemetry.event_table"] == "OBSERVABILITY.TELEMETRY.EVENTS"


def test_registry_url_is_lowercased(values):
    """Snowflake lowercases identifiers in registry paths. Mixed case here is
    the most common reason an SPCS service fails to pull its image."""
    url = values["service.registry_url"]
    assert url == url.lower(), url
    assert url.endswith("/observability/snow_gent/snow_gent_images")
    assert values["service.image_path"].startswith("/observability/")


def test_recipients_render_for_both_sql_and_env(values):
    assert values["notification.recipients_csv"] == "oncall@example.com"
    assert values["notification.recipients_sql"] == "'oncall@example.com'"


def test_account_event_table_prefix_toggles(tmp_path):
    raw = yaml.safe_load(VARS.read_text())
    raw["telemetry"]["set_account_event_table"] = False
    path = tmp_path / "d.yml"
    path.write_text(yaml.safe_dump(raw))

    assert load_vars(path)["telemetry.account_event_table_prefix"] == "-- "
    assert load_vars(VARS)["telemetry.account_event_table_prefix"] == ""


def test_dry_run_renders_as_a_lowercase_string(values):
    """The agent's config parser reads this out of an env var, not YAML."""
    assert values["behavior.dry_run"] in ("true", "false")


# -- validation -------------------------------------------------------------


def test_missing_file_explains_the_fix(tmp_path):
    with pytest.raises(RenderError, match="configure-deployment"):
        load_vars(tmp_path / "nope.yml")


def test_missing_required_value_is_rejected(tmp_path):
    raw = yaml.safe_load(VARS.read_text())
    del raw["agent"]["role"]
    path = tmp_path / "d.yml"
    path.write_text(yaml.safe_dump(raw))
    with pytest.raises(RenderError, match="agent.role"):
        load_vars(path)


def test_unknown_source_is_rejected(tmp_path):
    raw = yaml.safe_load(VARS.read_text())
    raw["telemetry"]["sources"] = "event_table,carrier_pigeon"
    path = tmp_path / "d.yml"
    path.write_text(yaml.safe_dump(raw))
    with pytest.raises(RenderError, match="carrier_pigeon"):
        load_vars(path)


def test_bad_severity_is_rejected(tmp_path):
    raw = yaml.safe_load(VARS.read_text())
    raw["behavior"]["min_severity_to_alert"] = "APOCALYPTIC"
    path = tmp_path / "d.yml"
    path.write_text(yaml.safe_dump(raw))
    with pytest.raises(RenderError, match="min_severity_to_alert"):
        load_vars(path)


def test_live_alerting_without_recipients_is_rejected(tmp_path):
    """dry_run=false plus no recipients is a deployment that alerts into the void."""
    raw = yaml.safe_load(VARS.read_text())
    raw["behavior"]["dry_run"] = False
    raw["notification"]["recipients"] = []
    path = tmp_path / "d.yml"
    path.write_text(yaml.safe_dump(raw))
    with pytest.raises(RenderError, match="nowhere to go"):
        load_vars(path)


def test_empty_recipients_are_fine_in_dry_run(tmp_path):
    raw = yaml.safe_load(VARS.read_text())
    raw["behavior"]["dry_run"] = True
    raw["notification"]["recipients"] = []
    path = tmp_path / "d.yml"
    path.write_text(yaml.safe_dump(raw))
    assert load_vars(path)["notification.recipients_csv"] == ""


# -- the shipped templates --------------------------------------------------


def test_every_shipped_template_renders(tmp_path):
    written, _ = render_all(VARS, TEMPLATES, tmp_path)
    assert len(written) >= 9


def test_no_unrendered_tokens_survive(tmp_path):
    written, _ = render_all(VARS, TEMPLATES, tmp_path)
    for path in written:
        assert "<%" not in path.read_text(), f"unrendered token in {path.name}"


def test_sql_lands_under_a_sql_subdirectory(tmp_path):
    written, _ = render_all(VARS, TEMPLATES, tmp_path)
    sql = [p for p in written if p.suffix == ".sql"]
    assert sql, "no SQL rendered"
    assert all(p.parent.name == "sql" for p in sql)
    assert all(not p.name.endswith(".tmpl") for p in sql)


def test_no_declared_variable_is_orphaned():
    """A declared-but-unused variable is a typo or config that no longer works."""
    assert unused_variables(TEMPLATES, VARS) == []


def test_skill_template_matches_the_live_deployment_file():
    """The skill's template is what every future deployment starts from.

    A key added to deployment.yml but not the template produces a deployment
    that renders fine today and breaks the next time someone runs the skill.
    """
    from snow_gent.render import _flatten

    template = (
        REPO
        / ".claude/skills/configure-deployment/assets/deployment.template.yml"
    )
    live_keys = set(_flatten(yaml.safe_load(VARS.read_text())))
    template_keys = set(_flatten(yaml.safe_load(template.read_text())))

    assert live_keys == template_keys, (
        f"only in deployment.yml: {sorted(live_keys - template_keys)}; "
        f"only in template: {sorted(template_keys - live_keys)}"
    )


def test_env_covers_every_setting_the_agent_reads(values):
    """ENV_MAP and Config.from_env must not drift apart."""
    from snow_gent import config as config_module

    source = (Path(config_module.__file__)).read_text()
    for name in ENV_MAP:
        assert name in source, f"{name} is rendered but never read by config.py"


def test_env_file_is_parseable(values):
    text = render_env(values)
    parsed = dict(
        line.split("=", 1) for line in text.splitlines() if line and not line.startswith("#")
    )
    assert parsed["SNOW_GENT_DATABASE"] == "OBSERVABILITY"
    assert set(parsed) == set(ENV_MAP)


def test_embed_model_agrees_between_ddl_and_agent(tmp_path):
    """A mismatch here is silent and permanent: lessons get embedded with one
    model and queried with another, so retrieval returns plausible nonsense."""
    written, values = render_all(VARS, TEMPLATES, tmp_path)
    ddl = next(p for p in written if p.name == "02_memory_tables.sql").read_text()
    env = next(p for p in written if p.name == "agent.env").read_text()

    model = values["cortex.embed_model"]
    assert f"'{model}'" in ddl
    assert f"SNOW_GENT_EMBED_MODEL={model}" in env


def test_service_spec_and_env_agree(tmp_path):
    """The deployed service and a local run must read identical settings."""
    written, values = render_all(VARS, TEMPLATES, tmp_path)
    spec = next(p for p in written if p.name == "06_service.sql").read_text()

    assert f"SNOW_GENT_EVENT_TABLE: {values['telemetry.event_table']}" in spec
    assert f"SNOW_GENT_CORTEX_MODEL: {values['cortex.model']}" in spec
    assert f'SNOW_GENT_DRY_RUN: "{values["behavior.dry_run"]}"' in spec
    assert f"image: {values['service.image_path']}" in spec
