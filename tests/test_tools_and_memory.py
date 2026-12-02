"""Tool dispatch and memory writes against model-chosen arguments.

The model picks every argument a tool receives. These pin that a strange
argument is an error the model can read and correct — never an exception that
escapes the loop, and never an unbounded read or write.
"""

import json

import pytest

from snow_gent.config import clamp
from snow_gent.cortex import Cortex
from snow_gent.memory import Memory, bounded_json
from snow_gent.skills import SkillLibrary
from snow_gent.tools import Tool, ToolRegistry, build_registry

# -- dispatch -----------------------------------------------------------------


@pytest.fixture
def registry():
    reg = ToolRegistry()
    reg.register(
        Tool(name="probe", description="stub", parameters={"q": "anything"},
             required=(), fn=lambda **kw: {"ok": True, **kw})
    )
    return reg


@pytest.mark.parametrize("bad", [["a", "b"], "just a string", 7, [{"q": 1}]])
def test_non_object_args_return_an_error_instead_of_raising(registry, bad):
    """`set(args) - ...` and `args.items()` raised on a list, outside any
    try/except, and took the whole cycle down."""
    result = registry.call("probe", bad)
    assert "error" in result and "JSON object" in result["error"]


def test_object_args_still_dispatch(registry):
    assert registry.call("probe", {"q": "x", "stray": 1}) == {"ok": True, "q": "x"}


# -- model-chosen limits ------------------------------------------------------


@pytest.fixture
def wired(make_config, fake_db, tmp_path):
    cfg = make_config()
    db = fake_db()
    memory = Memory(db, cfg, Cortex(db, cfg.cortex_model, cfg.embed_model))
    return db, build_registry(db, cfg, memory, SkillLibrary.load(tmp_path))


def test_recent_episodes_limit_is_bounded_in_sql(wired):
    db, registry = wired
    registry.call("recent_episodes", {"limit": 10_000_000})
    assert "LIMIT 50" in db.queries[0][0]


def test_search_memory_limit_is_bounded(wired):
    """Every lesson returned lands in the prompt and has its HIT_COUNT bumped."""
    db, registry = wired
    registry.call("search_memory", {"query": "timeouts", "limit": 10_000_000})
    assert "LIMIT 20" in db.queries[0][0]


def test_record_lesson_confidence_cannot_be_nan(wired):
    db, registry = wired
    registry.call(
        "record_lesson",
        {"kind": "CONTEXT", "pattern": "p", "lesson": "l", "confidence": "nan"},
    )
    insert_params = db.executed[-1][1]
    assert insert_params["confidence"] == 0.5


# -- clamp --------------------------------------------------------------------


def test_clamp_bounds_and_defaults():
    assert clamp(5, 0.0, 1.0, default=0.5) == 1.0
    assert clamp(-1, 0.0, 1.0, default=0.5) == 0.0
    assert clamp("0.25", 0.0, 1.0, default=0.5) == 0.25
    for bad in (float("nan"), float("inf"), None, "x", [], True):
        assert clamp(bad, 0.0, 1.0, default=0.5) == 0.5


# -- VARIANT payloads stay valid JSON -----------------------------------------


def test_bounded_json_passes_small_values_through():
    assert json.loads(bounded_json({"a": 1}, 1000)) == {"a": 1}


def test_bounded_json_is_valid_json_when_over_the_limit():
    """`json.dumps(x)[:limit]` cuts mid-token. PARSE_JSON rejects it, the
    EPISODES insert fails, and the cycle used to die on exactly the oversized
    error it was trying to record."""
    evidence = {"samples": [{"message": 'quote " and \\ slash ' * 50_000}]}
    text = bounded_json(evidence, 100_000)

    assert len(text) <= 100_000
    parsed = json.loads(text)
    assert parsed["truncated"] is True
    assert parsed["original_chars"] > 100_000


# -- dedupe by mode -----------------------------------------------------------


def _memory(make_config, fake_db, **overrides):
    cfg = make_config(**overrides)
    db = fake_db()
    return db, Memory(db, cfg, Cortex(db, cfg.cortex_model, cfg.embed_model))


def test_dry_run_dedupes_against_dry_run_alerts(make_config, fake_db):
    """Otherwise a day of dry-run ALERTS shows the same signature "paging"
    every cycle and says nothing about what going live would feel like."""
    db, memory = _memory(make_config, fake_db, dry_run=True)
    memory.recently_alerted("fp")
    assert "'DRY_RUN'" in db.queries[0][0]


def test_live_mode_ignores_dry_run_alerts(make_config, fake_db):
    """A rehearsal must never swallow the first real page after the switch."""
    db, memory = _memory(
        make_config, fake_db, dry_run=False, alert_recipients=("oncall@example.com",)
    )
    memory.recently_alerted("fp")
    sql = db.queries[0][0]
    assert "'SENT'" in sql and "DRY_RUN" not in sql and "FAILED" not in sql


def test_suppress_never_shortens_an_existing_mute(make_config, fake_db):
    """A week-long mute from a NOISE verdict must not replace an indefinite
    one a human wrote by hand."""
    db, memory = _memory(make_config, fake_db)
    memory.suppress("fp", reason="r", hours=24)
    sql = db.executed[0][0]
    assert "t.SUPPRESS_UNTIL IS NULL" in sql and "GREATEST(t.SUPPRESS_UNTIL" in sql
