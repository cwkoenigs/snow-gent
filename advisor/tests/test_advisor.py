"""The advisor: a learner that is only useful if it is right, and only safe if
it cannot act.

Three things are pinned here. That the maths in `bandit.py` is the maths it
claims to be. That the sizing model learns each job's real response to size —
including under the bias real fleets have, where naive pooling learns the
opposite of the truth. And that the package has no way to change a warehouse.
"""

import math
import random
import re
from pathlib import Path

import pytest
import yaml

from snow_advisor import deploy, sizing
from snow_advisor.bandit import LinearModel, NoiseEstimate
from snow_advisor.config import AdvisorConfig
from snow_advisor.run import Advisor
from snow_advisor.simulator import SimJob, simulate
from snow_advisor.sizing import SIZES, Observation, SizingModel, size_index
from snow_advisor.store import AdvisorStore, to_observations
from snow_core.env import ConfigError
from snow_core.templates import RenderError

# -- the linear model ---------------------------------------------------------


def test_model_recovers_known_weights():
    rng = random.Random(1)
    model = LinearModel(prior_precision=[0.001, 0.001, 0.001])
    for _ in range(400):
        x = [1.0, rng.uniform(-3, 3), rng.uniform(-3, 3)]
        model.update(x, 2.0 - 0.7 * x[1] + 0.3 * x[2] + rng.gauss(0, 0.05))
    assert model.theta == pytest.approx([2.0, -0.7, 0.3], abs=0.02)


def test_incremental_inverse_matches_a_direct_solve():
    """Sherman-Morrison is exact. After any number of updates A^-1 must still
    be the inverse of A, or every width and every weight is quietly wrong."""
    rng = random.Random(2)
    prior = [0.5, 2.0]
    model = LinearModel(prior_precision=list(prior))
    a = [[prior[0], 0.0], [0.0, prior[1]]]
    for _ in range(50):
        x = [rng.uniform(-2, 2), rng.uniform(-2, 2)]
        model.update(x, rng.gauss(0, 1))
        for i in range(2):
            for j in range(2):
                a[i][j] += x[i] * x[j]
    det = a[0][0] * a[1][1] - a[0][1] * a[1][0]
    direct = [[a[1][1] / det, -a[0][1] / det], [-a[1][0] / det, a[0][0] / det]]
    for i in range(2):
        assert model.a_inv[i] == pytest.approx(direct[i], rel=1e-9)


def test_uncertainty_shrinks_only_where_there_is_evidence():
    """A hundred runs at one size say nothing about the slope across sizes.
    This is the property that separates a recommendation from a guess."""
    model = LinearModel(prior_precision=[1.0, 1.0])
    before_seen, before_unseen = model.width([1.0, 0.0]), model.width([1.0, 5.0])
    for _ in range(100):
        model.update([1.0, 0.0], 3.0)
    assert model.width([1.0, 0.0]) < before_seen / 5
    assert model.width([1.0, 5.0]) > before_unseen * 0.9


@pytest.mark.parametrize("bad", [float("nan"), float("inf")])
def test_non_finite_observations_are_refused(bad):
    """One NaN spreads through A^-1 and poisons every later prediction."""
    model = LinearModel(prior_precision=[1.0, 1.0])
    with pytest.raises(ValueError):
        model.update([1.0, 2.0], bad)
    with pytest.raises(ValueError):
        model.update([1.0, bad], 2.0)
    assert model.n == 0


def test_zero_prior_precision_is_refused():
    with pytest.raises(ValueError):
        LinearModel(prior_precision=[1.0, 0.0])


def test_noise_estimate_stays_wide_until_it_has_data():
    noise = NoiseEstimate()
    noise.observe(0.01)
    assert noise.sigma == noise.initial, "confident after one observation"
    for _ in range(50):
        noise.observe(0.2)
    assert noise.sigma == pytest.approx(0.2, abs=0.02)


# -- sizes --------------------------------------------------------------------


@pytest.mark.parametrize(
    "name, index",
    [("X-Small", 0), ("XSMALL", 0), ("x-small", 0), ("Medium", 2), ("2X-Large", 5),
     ("XXLARGE", 5), ("X4LARGE", 7), ("4X-Large", 7)],
)
def test_every_spelling_of_a_size_is_recognised(name, index):
    assert size_index(name) == index


@pytest.mark.parametrize("name", [None, "", "Gigantic", "Snowpark-Optimized"])
def test_unknown_sizes_are_not_guessed(name):
    assert size_index(name) is None


# -- learning a response curve ------------------------------------------------


def runs_for(job: SimJob, sizes: list[int], n: int, seed: int = 0) -> list[Observation]:
    rng = random.Random(seed)
    return [job.run(sizes[i % len(sizes)], rng) for i in range(n)]


def test_a_job_that_does_not_scale_is_moved_down():
    """Mostly fixed overhead: a bigger warehouse buys almost nothing."""
    job = SimJob("p/wasteful/WH", work=40, overhead=120, scaling=0.1, gb=5, start_size=4)
    model = SizingModel(time_value_credits_per_hour=1.0)
    # It has been tried on smaller sizes; its most recent run is on X-Large.
    model.fit(runs_for(job, [2, 3, 4], 60))

    rec = model.recommend(job.key)
    assert rec.kind == "CHANGE"
    assert rec.current_size == SIZES[4]
    assert rec.recommended_size == SIZES[2]
    assert rec.saving_fraction > 0.3


def test_a_job_that_scales_well_is_not_moved_down():
    """Halves with every step, so every size costs about the same and the
    faster one wins once anyone's time is worth anything."""
    job = SimJob("p/scales/WH", work=4000, overhead=1, scaling=1.0, gb=50, start_size=3)
    model = SizingModel(time_value_credits_per_hour=1.0)
    model.fit(runs_for(job, [3, 2, 4, 3, 2, 4], 60))

    rec = model.recommend(job.key)
    assert size_index(rec.recommended_size) >= 3


def test_time_value_is_what_trades_speed_for_spend():
    job = SimJob("p/mid/WH", work=3000, overhead=5, scaling=0.6, gb=20, start_size=2)
    runs = runs_for(job, [0, 1, 2, 3, 4], 100)

    def recommended(time_value: float) -> int:
        model = SizingModel(time_value)
        model.fit(runs)
        return size_index(model.recommend(job.key).recommended_size)

    assert recommended(0.0) < recommended(50.0)


def test_predictions_match_the_true_curve_at_sizes_that_were_run():
    job = SimJob("p/j/WH", work=900, overhead=20, scaling=0.7, gb=10, start_size=2)
    model = SizingModel()
    model.fit(runs_for(job, [1, 2, 3], 90))

    rec = model.recommend(job.key)
    for estimate in rec.estimates:
        size = size_index(estimate.size)
        if size in (1, 2, 3):
            assert estimate.seconds == pytest.approx(job.expected_seconds(size), rel=0.15)


# -- a recommendation is not an experiment ------------------------------------


def test_no_recommendation_before_there_is_enough_data():
    job = SimJob("p/new/WH", work=500, overhead=5, scaling=0.5, gb=5, start_size=2)
    model = SizingModel()
    model.fit(runs_for(job, [2], sizing.MIN_RUNS - 1))
    assert model.recommend(job.key) is None


def test_a_job_seen_at_one_size_is_never_told_to_change():
    """With no evidence about how it responds to size, the only honest outputs
    are "keep" and "this would be worth trying"."""
    job = SimJob("p/single/WH", work=40, overhead=120, scaling=0.1, gb=5, start_size=4)
    model = SizingModel()
    model.fit(runs_for(job, [4], 200))

    rec = model.recommend(job.key)
    assert rec.kind == "KEEP"
    assert rec.recommended_size == SIZES[4]
    assert rec.saving_fraction == 0.0


def test_a_well_known_fleet_curve_does_not_license_moving_an_untested_job():
    """The case the single-job test above cannot see. Once many other jobs have
    run at several sizes, the fleet-wide curve is known precisely — and it
    would be easy to let that confidence stand in for evidence about *this*
    job. It must not: jobs differ by a factor of several in how they scale."""
    rng = random.Random(9)
    log = []
    for i in range(30):
        other = SimJob(f"p/other{i}/WH", work=800, overhead=10, scaling=0.9, gb=20, start_size=3)
        log += [other.run([2, 3, 4][n % 3], rng) for n in range(30)]
    # Scales far worse than the fleet, and has only ever run on X-Large.
    odd = SimJob("p/odd/WH", work=40, overhead=300, scaling=0.05, gb=5, start_size=4)
    log += [odd.run(4, rng) for _ in range(40)]

    model = SizingModel()
    model.fit(log)
    rec = model.recommend(odd.key)

    assert rec.kind == "KEEP" and rec.recommended_size == SIZES[4]
    assert rec.explore_size in (SIZES[3], SIZES[5], None)


def test_a_size_is_only_recommended_after_the_job_has_run_on_it():
    job = SimJob("p/wasteful/WH", work=40, overhead=120, scaling=0.1, gb=5, start_size=4)
    model = SizingModel()
    model.fit(runs_for(job, [4, 3], 40))

    rec = model.recommend(job.key)
    assert size_index(rec.recommended_size) in (3, 4)


def test_experiments_stay_within_one_step_of_what_has_been_run():
    job = SimJob("p/single/WH", work=40, overhead=120, scaling=0.1, gb=5, start_size=4)
    model = SizingModel()
    model.fit(runs_for(job, [4], 50))

    rec = model.recommend(job.key)
    if rec.explore_size is not None:
        assert abs(size_index(rec.explore_size) - 4) == 1


def test_max_size_caps_what_is_recommended_and_what_is_tried():
    job = SimJob("p/scales/WH", work=40000, overhead=1, scaling=1.0, gb=500, start_size=2)
    model = SizingModel(time_value_credits_per_hour=100.0)
    model.fit(runs_for(job, [0, 1, 2], 90))

    rec = model.recommend(job.key, max_size=3)
    assert size_index(rec.recommended_size) <= 3
    assert rec.explore_size is None or size_index(rec.explore_size) <= 3
    assert all(size_index(e.size) <= 3 for e in rec.estimates)


def test_the_same_log_always_gives_the_same_answer():
    """Recommendations must be reproducible from ADVISOR_JOB_RUNS alone."""
    job = SimJob("p/j/WH", work=900, overhead=20, scaling=0.4, gb=10, start_size=3)
    runs = runs_for(job, [3, 2, 1], 60)
    first, second = SizingModel(), SizingModel()
    first.fit(runs)
    second.fit(list(runs))
    assert first.recommend(job.key) == second.recommend(job.key)


def test_unusable_runs_are_ignored():
    model = SizingModel()
    used = model.fit(
        [
            Observation("k", 2, 0.0, 1.0),            # no runtime
            Observation("k", 2, float("nan"), 1.0),
            Observation("k", 99, 10.0, 1.0),          # not a size
            Observation("k", 2, 10.0, -1.0),
            Observation("k", 2, 10.0, 1.0),
        ]
    )
    assert used == 1


# -- the fleet ----------------------------------------------------------------


def test_size_effect_is_learned_within_jobs_not_across_them():
    """Heavy jobs sit on big warehouses, so across the fleet bigger goes with
    slower. A model that pooled jobs would learn that scaling up hurts. The
    true effect of a size step on log runtime is negative for every job here."""
    result = simulate(n_jobs=40, rounds=25, seed=7)
    assert result["fleet_scaling_slope"] < 0


@pytest.mark.parametrize("seed", [7, 11, 23])
def test_acting_on_the_advice_drives_cost_toward_the_optimum(seed):
    """The end-to-end claim: against jobs whose true curves are known, the
    fleet ends far closer to the cheapest possible configuration than it
    started. Excess cost is measured against an oracle that knows every curve."""
    result = simulate(n_jobs=40, rounds=30, seed=seed)
    assert result["excess_cost_start"] > 0.3
    assert result["excess_cost_end"] < 0.10
    assert result["excess_cost_end"] < result["excess_cost_start"] / 4


def test_without_trial_runs_there_is_nothing_to_learn_from():
    """The limit of recommend-only, stated as a test so nobody is surprised by
    it: if every job only ever runs at one size, the advisor cannot know how
    any of them would respond to another, and correctly recommends nothing."""
    result = simulate(n_jobs=40, rounds=30, seed=7, follow_experiments=False)
    assert result["excess_cost_end"] == pytest.approx(result["excess_cost_start"])


# -- reading the run log ------------------------------------------------------


def row(**kw):
    base = {
        "PROJECT": "churn", "JOB": "train", "ENV": "prod", "WAREHOUSE_NAME": "ML_WH",
        "WAREHOUSE_SIZE": "Large", "EXECUTION_SECONDS": 120.0, "BYTES_SCANNED": 5 * 1024**3,
    }
    base.update(kw)
    return base


def test_rows_become_observations_keyed_by_job_and_warehouse():
    observations, identity = to_observations([row(), row(WAREHOUSE_NAME="OTHER_WH")])
    assert len(observations) == 2
    assert observations[0].size == 3 and observations[0].gb_scanned == pytest.approx(5.0)
    assert observations[0].key != observations[1].key
    assert identity[observations[0].key] == ("churn", "train", "prod", "ML_WH")


@pytest.mark.parametrize(
    "bad",
    [
        {"WAREHOUSE_SIZE": "Snowpark-Optimized"},
        {"WAREHOUSE_SIZE": None},
        {"EXECUTION_SECONDS": 0},
        {"EXECUTION_SECONDS": None},
        {"EXECUTION_SECONDS": "soon"},
        {"PROJECT": None},
        {"JOB": ""},
    ],
)
def test_rows_that_cannot_be_learned_from_are_skipped(bad):
    observations, _ = to_observations([row(**bad)])
    assert observations == []


# -- a pass -------------------------------------------------------------------


def test_a_pass_records_itself_and_writes_recommendations(make_config, fake_db):
    job = SimJob("x", work=40, overhead=120, scaling=0.1, gb=5, start_size=4)
    rng = random.Random(3)
    rows = []
    for i in range(60):
        size = [2, 3, 4][i % 3]     # most recent run is on the largest
        obs = job.run(size, rng)
        rows.append(
            row(WAREHOUSE_SIZE=SIZES[size], EXECUTION_SECONDS=obs.seconds,
                BYTES_SCANNED=obs.gb_scanned * 1024**3)
        )
    db = fake_db(query_results=[rows])
    summary = Advisor(db, make_config()).run()

    assert "error" not in summary
    assert summary["runs_used"] == 60 and summary["recommendations"] == 1
    assert summary["changes"] == 1

    written = [params for sql, params in db.executed if "ADVISOR_RECOMMENDATIONS" in sql]
    assert len(written) == 1
    assert written[0]["project"] == "churn" and written[0]["kind"] == "CHANGE"
    assert size_index(written[0]["recommended_size"]) < 4

    finish_sql, finish = db.executed[-1]
    assert "ADVISOR_PASSES" in finish_sql and finish["status"] == "OK"
    # The pass records what it ran with, so a reader of the recommendations
    # (the console, a person) needs no access to the advisor's configuration.
    assert finish["time_value"] == 1.0 and finish["max_size"] == "2X-Large"


def test_a_failed_footprint_refresh_does_not_fail_the_pass(make_config, fake_db, monkeypatch):
    """The map needs ACCESS_HISTORY, which not every account or role has. A
    pass that produced recommendations is still a good pass."""
    db = fake_db()
    advisor = Advisor(db, make_config())

    def broken():
        raise RuntimeError("ACCESS_HISTORY requires Enterprise Edition")

    monkeypatch.setattr(advisor.store, "refresh_footprint", broken)
    summary = advisor.run()

    assert "error" not in summary
    assert summary["footprint_refreshed"] is False
    assert db.executed[-1][1]["status"] == "OK"


def test_a_failed_pass_is_recorded_not_raised(make_config, fake_db, monkeypatch):
    db = fake_db()
    advisor = Advisor(db, make_config())

    def broken(days):
        raise RuntimeError("ACCOUNT_USAGE not granted")

    monkeypatch.setattr(advisor.store, "ingest", broken)
    summary = advisor.run()

    assert "ACCOUNT_USAGE not granted" in summary["error"]
    assert db.executed[-1][1]["status"] == "FAILED"


def test_max_size_setting_reaches_the_model(make_config, fake_db):
    job = SimJob("x", work=40000, overhead=1, scaling=1.0, gb=500, start_size=1)
    rng = random.Random(4)
    rows = []
    for i in range(90):
        size = [0, 1, 2][i % 3]
        obs = job.run(size, rng)
        rows.append(
            row(WAREHOUSE_SIZE=SIZES[size], EXECUTION_SECONDS=obs.seconds,
                BYTES_SCANNED=obs.gb_scanned * 1024**3)
        )
    db = fake_db(query_results=[rows])
    cfg = make_config(max_size="Medium", time_value=100.0)
    Advisor(db, cfg).run()

    written = [p for sql, p in db.executed if "ADVISOR_RECOMMENDATIONS" in sql][0]
    assert size_index(written["recommended_size"]) <= 2


# -- it cannot act ------------------------------------------------------------

ADVISOR_DIR = Path(sizing.__file__).parent


def test_the_advisor_only_writes_to_its_own_tables(make_config, fake_db):
    """Every statement the store issues, checked: writes go to ADVISOR_* tables
    in the agent's schema and nowhere else."""
    db = fake_db()
    store = AdvisorStore(db, make_config())
    pass_id = store.start_pass()
    store.ingest(7)
    store.load_runs()
    store.refresh_footprint()
    store.finish_pass(pass_id, "OK", {})

    statements = [sql for sql, _ in db.executed + db.queries]
    assert statements
    for sql in statements:
        target = re.search(r"\b(?:INSERT(?: OVERWRITE)? INTO|MERGE INTO|UPDATE)\s+(\S+)", sql)
        if target:
            assert ".ADVISOR_" in target.group(1), f"writes outside its tables: {target.group(1)}"
        assert not re.search(r"\b(ALTER|DROP|CREATE|GRANT|CALL)\b", sql, re.I)


def test_no_advisor_source_can_alter_a_warehouse():
    """Recommend-only is structural. Turning a recommendation into an action is
    a deliberate change with its own guardrails, not a line added here — if
    this test is in your way, that is the conversation to have first."""
    forbidden = re.compile(
        r"ALTER\s+WAREHOUSE|WAREHOUSE_SIZE\s*=|\bSUSPEND\b|\bRESUME\b", re.I
    )
    for path in ADVISOR_DIR.glob("*.py"):
        code = "\n".join(
            line for line in path.read_text().splitlines()
            if not line.lstrip().startswith("#")
        )
        code = re.sub(r'""".*?"""', "", code, flags=re.S)
        assert not forbidden.search(code), f"{path.name} contains a warehouse-changing statement"


def test_sigma_is_finite_after_a_real_fit():
    result = simulate(n_jobs=10, rounds=8, seed=1)
    assert math.isfinite(result["noise_sigma"]) and result["noise_sigma"] > 0


# -- its own settings ---------------------------------------------------------


def test_settings_are_read_from_the_advisors_own_prefix(monkeypatch):
    monkeypatch.setenv("SNOW_ADVISOR_SCHEMA", "SIZING")
    monkeypatch.setenv("SNOW_ADVISOR_MAX_SIZE", "Large")
    cfg = AdvisorConfig.from_env()
    assert cfg.table("ADVISOR_PASSES") == "OBSERVABILITY.SIZING.ADVISOR_PASSES"
    assert cfg.max_size == "Large"


@pytest.mark.parametrize(
    "key, value",
    [("SNOW_ADVISOR_MAX_SIZE", "Enormous"), ("SNOW_ADVISOR_TIME_VALUE", "-1"),
     ("SNOW_ADVISOR_TIME_VALUE", "nan")],
)
def test_bad_settings_are_errors_here(monkeypatch, key, value):
    """The agent corrects a bad setting and keeps running, because it is the
    monitor. This is a batch job whose output someone reads: a pass that quietly
    used a different setting from the one written down would be worse than one
    that refused to start."""
    monkeypatch.setenv(key, value)
    with pytest.raises(ConfigError):
        AdvisorConfig.from_env()


# -- its own deployment file --------------------------------------------------


def test_the_shipped_config_renders_completely(tmp_path):
    written, values = deploy.render_all(out_dir=tmp_path)
    names = sorted(p.name for p in written)
    assert names == ["00_schema.sql", "10_tables.sql", "advisor.env"]
    assert values["advisor.fqn"] == "OBSERVABILITY.ADVISOR"
    for path in written:
        assert "<%" not in path.read_text(), f"unrendered token in {path.name}"


def test_tables_are_created_in_the_advisors_schema_not_the_agents(tmp_path):
    written, _ = deploy.render_all(out_dir=tmp_path)
    tables = next(p for p in written if p.name == "10_tables.sql").read_text()
    assert "USE SCHEMA OBSERVABILITY.ADVISOR;" in tables
    assert "SNOW_GENT." not in tables


def test_rendered_env_is_exactly_what_the_config_reads(tmp_path, monkeypatch):
    """Render and the running pass must agree, or a rendered deployment starts
    on defaults nobody chose."""
    written, values = deploy.render_all(out_dir=tmp_path)
    env = next(p for p in written if p.name == "advisor.env").read_text()
    source = Path(deploy.__file__).with_name("config.py").read_text()
    for line in env.splitlines():
        if line and not line.startswith("#"):
            name, _, value = line.partition("=")
            assert name in source, f"{name} is rendered but never read"
            monkeypatch.setenv(name, value)

    cfg = AdvisorConfig.from_env()
    assert cfg.table("X") == f"{values['advisor.fqn']}.X"
    assert cfg.time_value == float(values["sizing.time_value_credits_per_hour"])
    assert cfg.max_size == values["sizing.max_size"]


def _variant(tmp_path, **changes):
    raw = yaml.safe_load(deploy.DEFAULT_VARS.read_text())
    for dotted, value in changes.items():
        section, key = dotted.split("__")
        raw[section][key] = value
    path = tmp_path / "advisor.yml"
    path.write_text(yaml.safe_dump(raw))
    return path


@pytest.mark.parametrize(
    "changes, message",
    [
        ({"sizing__max_size": "Enormous"}, "sizing.max_size"),
        ({"sizing__time_value_credits_per_hour": -1}, "non-negative"),
        ({"sizing__time_value_credits_per_hour": "lots"}, "must be a number"),
        ({"advisor__schema": "ADVISOR; DROP SCHEMA X"}, "plain unquoted identifier"),
        ({"advisor__role": ""}, "missing required"),
    ],
)
def test_invalid_config_is_refused_at_render(tmp_path, changes, message):
    with pytest.raises(RenderError, match=message):
        deploy.load_vars(_variant(tmp_path, **changes))
