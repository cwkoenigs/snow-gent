"""Two regressions the audit caught: env precedence and the feedback link.

Both were cases where the documentation and the code disagreed — the kind of
defect that survives review because each side reads correctly on its own.
"""

from datetime import UTC, datetime

import pytest

from snow_core.env import load_env_file
from snow_gent.__main__ import DEFAULT_ENV_FILES
from snow_gent.collect import SignalGroup
from snow_gent.notify import format_body

# -- env file precedence ----------------------------------------------------


def test_dotenv_is_loaded_before_the_rendered_file():
    """.env.example promises local overrides beat build/agent.env. First file
    to define a key wins, so .env must come first."""
    assert [p.name for p in DEFAULT_ENV_FILES] == [".env", "agent.env"]


def test_local_override_wins_over_the_rendered_value(tmp_path, monkeypatch):
    monkeypatch.delenv("SNOW_GENT_LOOKBACK_MINUTES", raising=False)
    dotenv = tmp_path / ".env"
    rendered = tmp_path / "agent.env"
    dotenv.write_text("SNOW_GENT_LOOKBACK_MINUTES=60\n")
    rendered.write_text("SNOW_GENT_LOOKBACK_MINUTES=15\nSNOW_GENT_SCHEMA=S\n")

    import os

    load_env_file(dotenv)
    load_env_file(rendered)
    try:
        assert os.environ["SNOW_GENT_LOOKBACK_MINUTES"] == "60"
        assert os.environ["SNOW_GENT_SCHEMA"] == "S", "non-conflicting keys still load"
    finally:
        for key in ("SNOW_GENT_LOOKBACK_MINUTES", "SNOW_GENT_SCHEMA"):
            os.environ.pop(key, None)


def test_a_real_environment_variable_always_wins(tmp_path, monkeypatch):
    """SPCS sets these in the service spec; a file baked into the image must
    never override the deployed configuration."""
    monkeypatch.setenv("SNOW_GENT_SCHEMA", "FROM_SPCS")
    env_file = tmp_path / ".env"
    env_file.write_text("SNOW_GENT_SCHEMA=FROM_FILE\n")

    import os

    load_env_file(env_file)
    assert os.environ["SNOW_GENT_SCHEMA"] == "FROM_SPCS"


def test_loader_ignores_comments_and_blank_lines(tmp_path, monkeypatch):
    monkeypatch.delenv("SNOW_GENT_X", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text('\n# a comment\n\nSNOW_GENT_X="quoted"\nnot-a-pair\n')

    import os

    assert load_env_file(env_file) == 1
    try:
        assert os.environ["SNOW_GENT_X"] == "quoted"
    finally:
        os.environ.pop("SNOW_GENT_X", None)


# -- the feedback link ------------------------------------------------------


@pytest.fixture
def group():
    now = datetime(2026, 8, 1, 2, 15, tzinfo=UTC)
    return SignalGroup(
        fingerprint="fp-1", source="task_history", scope="D.S.T",
        sample_message="boom", occurrences=2, first_seen=now, last_seen=now,
    )


def test_feedback_link_follows_the_deployment(make_config, group):
    """A hardcoded schema would send a second environment's verdicts into the
    first environment's learning loop, silently."""
    cfg = make_config(database="OBS_DEV", schema="AGENT_DEV")
    body = format_body(
        cfg,
        {"severity": "HIGH", "summary": "s", "confidence": 0.8, "recommended_actions": []},
        group,
        {"episode_id": "E-abc"},
    )
    assert "CALL OBS_DEV.AGENT_DEV.SUBMIT_FEEDBACK('E-abc'" in body
    assert "OBSERVABILITY.SNOW_GENT" not in body


def test_alert_body_leads_with_the_summary(make_config, group):
    """Read on a phone at 3am: the outcome comes first, detail after."""
    body = format_body(
        make_config(),
        {
            "severity": "CRITICAL",
            "summary": "Ingestion is down.",
            "confidence": 0.9,
            "likely_cause": "A REVOKE at 11:50.",
            "recommended_actions": ["Check grants"],
        },
        group,
        {"episode_id": "E-abc"},
    )
    assert body.startswith("Ingestion is down.")
    assert body.index("Likely cause") < body.index("Sample error")
