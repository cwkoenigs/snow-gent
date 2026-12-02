# The advisor

The agent watches for things going wrong. The advisor watches things going
normally and works out what normal costs: what each job touches, how long it
takes, and which warehouse size it should run on.

**It only recommends.** Nothing it does changes a warehouse. It reads query
history and writes rows to three tables in the agent's schema.

## The contract: one query tag

The advisor attributes work to jobs through `QUERY_TAG`. Whatever launches your
jobs sets this once per session, before running anything:

```sql
ALTER SESSION SET QUERY_TAG =
  '{"project": "churn-model", "job": "train", "run_id": "2026-12-01T06:00Z-a1b2", "env": "prod"}';
```

| Field | Required | Meaning |
|---|---|---|
| `project` | yes | The thing a team would name when asked what they work on |
| `job` | yes | One repeatable unit of work within it |
| `run_id` | yes | Unique per execution; groups a run's statements together |
| `env` | no | `prod`, `dev`, … Runs in different environments are learned separately |

That is the whole integration. The advisor needs nothing else from the deploy
tool and knows nothing about it. Statements without the tag are still monitored
by the agent; they are simply not attributed to a job.

## What you get

Three layers, each usable without the next.

**The map** — `ADVISOR_PROJECT_FOOTPRINT`. Every table, view, and stage a
project's jobs read or wrote in the last 30 days, and every warehouse they ran
on. Needs Enterprise Edition for the object rows (it is built on
`ACCESS_HISTORY`).

```sql
SELECT OBJECT_DOMAIN, OBJECT_NAME, DIRECTION, QUERIES, LAST_SEEN
FROM OBSERVABILITY.SNOW_GENT.ADVISOR_PROJECT_FOOTPRINT
WHERE PROJECT = 'churn-model'
ORDER BY OBJECT_DOMAIN, OBJECT_NAME;
```

**The baselines** — `ADVISOR_JOB_BASELINES`. For each job at each size it has
run on: run count, median and p90 runtime, volume scanned, how often it spills
to remote storage, how much of its time is spent queued, and estimated credits
per run. Plain statistics, no model.

**The recommendations** — `ADVISOR_LATEST_RECOMMENDATIONS`. For each job, the
warehouse size the learner thinks it should use, with the expected runtime and
credits at every size and a one-line rationale.

```sql
SELECT PROJECT, JOB, WAREHOUSE_NAME, CURRENT_SIZE, RECOMMENDED_SIZE,
       ROUND(SAVING_FRACTION * 100) AS PCT_BETTER, RATIONALE
FROM OBSERVABILITY.SNOW_GENT.ADVISOR_LATEST_RECOMMENDATIONS
WHERE KIND = 'CHANGE'
ORDER BY SAVING_FRACTION DESC;
```

## Seeing it

The console has an **Advisor** page with all three layers: recommendations with
the estimate at every size, projects ranked by compute, and what a selected
project touches. `make console-demo` shows it on synthetic data.

## Running it

```bash
make advisor-sql                          # once: create the tables and views
uv run snow-gent advise --backfill-days 90   # once: read existing history
make advise                               # thereafter, daily
make advise-simulate                      # any time: check the learner, no connection
```

A commented task at the bottom of `sql/08_advisor.sql.tmpl` schedules the daily
pass. Each pass writes a row to `ADVISOR_PASSES`.

## How it learns

It is a contextual bandit, the simplest form of reinforcement learning: one
decision per job run, a measurable cost for the outcome, no long-term planning.
It is written from scratch in `advisor/bandit.py` and `advisor/sizing.py` with
no numerical dependencies.

For every job it learns a **response curve**: how runtime changes with
warehouse size. Some jobs halve with every size step and cost the same on any
warehouse. Others barely speed up and are being overpaid for. The curve is what
tells them apart.

The cost of a run is

```
credits for the compute  +  time_value × hours it took
```

`advisor.time_value_credits_per_hour` in `deployment.yml` is the one knob that
matters. At `0` the advisor only minimises spend and favours small warehouses.
Raise it and it becomes willing to pay for speed.

Three design points are load-bearing:

- **Size effects are learned within a job, never across jobs.** Heavy jobs are
  put on big warehouses, so across a fleet bigger goes with slower. A model
  that pooled jobs learns that scaling up hurts. On the simulated fleet a naive
  fit gets a slope of +0.3 to +0.5 per size step where the truth is negative.
- **It tracks how sure it is.** A job seen only on Medium has a well-known
  runtime on Medium and an unknown one everywhere else. A size is recommended
  only when the job has run on it and its runtime there is known to roughly
  ±40%.
- **The model is rebuilt from the run log on every pass.** There is no stored
  model to drift or corrupt, and the same rows always give the same answer.

## Recommendations and experiments are different things

Each row carries two outputs:

- `RECOMMENDED_SIZE` with `KIND = CHANGE` — there is evidence. The job has
  actually run on that size and it is clearly better. A job is never told to
  move to a size it has not run on, however well the fleet-wide curve is known:
  jobs differ by a factor of several in how they scale.
- `EXPLORE_SIZE` — a size the job has not run on, where one trial run would be
  informative and might be a clear win. Always within one step of a size the
  job has already used. This is where the fleet-wide curve earns its keep: it
  picks the trial worth running.

**This matters more than anything else on this page.** The advisor cannot learn
how a job responds to a size it has never run on. If every job only ever runs at
one size, it will correctly recommend nothing, forever. Someone has to act on
the `EXPLORE_SIZE` suggestions, or jobs must already vary in size, for it to
have anything to learn from.

The simulator shows both cases. With trial runs followed, a fleet starting
18–125% above the cheapest possible configuration ends 3–6% above it, and that
figure includes the cost of the trial runs themselves. With no trial runs, it
ends exactly where it started.

## What the estimates are not

- **Not a bill.** Credits are estimated as execution time × the size's hourly
  rate. That ignores idle time before auto-suspend, the 60-second minimum, and
  other work sharing the warehouse.
- **Not concurrency-aware.** Queue time is recorded and reported in the
  baselines but is not part of the model. A job that is slow because its
  warehouse is busy needs a different fix than a different size.
- **Standard warehouses only.** Runs on Snowpark-optimised or other
  non-standard sizes are skipped.

## Toward automated decisions

The recommendations are logged so they can be judged before anything acts on
them. The path from here, in order:

1. Run in recommend-only mode and have people act on a sample by hand.
2. Compare predicted runtime against what actually happened after each change.
   The data for this is already in `ADVISOR_JOB_RUNS`.
3. Only then add an actuator — and put it behind deterministic limits, the way
   `runner._enforce` sits in front of alerts: an allowlist of warehouses, a
   maximum step per change, a cooldown, automatic revert if runtime regresses.

`tests/test_advisor.py` fails if anything in the advisor package contains a
statement that changes a warehouse. That test is the gate for step 3.
