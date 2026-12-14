# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with
code in this repository.

## What this is

Tooling for operating a Snowflake estate too large to hold in your head. Four
pieces, each answering a different question, on one shared core:

| Piece | Question | Lives in | Config |
|---|---|---|---|
| **Agent** | What is breaking? | `src/snow_gent/`, `sql/`, `skills/` | `deployment.yml` |
| **Advisor** | What does each job cost, and what should it run on? | `advisor/` | `advisor/advisor.yml` |
| **Infra monitor** | What exists, and how is it organised? | `infra_monitor/v2/` | `infra_monitor/v2/monitor.yml` |
| **Console** | How do people see and steer it? | `console/` | (reads the agent's) |
| *Core* | *shared by all four* | `src/snow_core/` | — |

They share a repo because they deploy together and change together, not
because they are one program. See `README.md` for the overview and
`docs/architecture.md` for the component map.

## The pieces stay separable

**Core imports none of the pieces. Each piece imports core and no other piece.**
`tests/test_boundaries.py` enforces it by parsing every import.

Each piece has its own folder, its own config file, and its own Snowflake
schema, so any of them can be lifted into its own repo by moving its folder.
That only stays true if nothing reaches across. The rule is not style: when the
advisor borrowed the agent's config, a typo in a sizing setting could stop the
alerting service.

- Two pieces need the same code → it goes in `snow_core`, which must not name
  or know about any piece.
- One piece needs another's data → it reads the other's **tables**. The console
  knows the advisor only as `console.advisor_fqn`, a schema name.
- Two exceptions exist, both in the console and both written out in the test:
  it may import `snow_gent.config` (the agent's settings, nothing that acts),
  and `demo.py` may import the advisor's model to generate realistic demo rows.

Do not add a third exception to make something convenient.

## Commands

```bash
make install    # uv venv + dev deps
make check      # lint + tests + verify templates render — run before finishing
make render     # deployment.yml -> build/ (and snowflake.yml at the repo root)
make run-once   # one cycle against a real account (needs .env for credentials)
make reflect    # the learning pass (credit assignment, distillation, retirement)
make doctor     # verify connectivity, grants, Cortex, notification integration
make sql        # render, then apply build/sql/0*.sql in order
make build      # docker build --platform linux/amd64
make check-all  # every piece's checks in one go
```

`make check` covers the agent and the shared core, including the boundary test.

The advisor is a separate piece with its own commands:

```bash
make advisor-render    # advisor/advisor.yml -> advisor/build/ (SQL + advisor.env)
make advisor-check     # ruff + pytest on the advisor (no connection)
make advisor-sql       # create its schema, tables and views
make advise            # read query history, learn, log recommendations
make advise-simulate   # check the sizing learner on a synthetic fleet (no connection)
```

The console is a separate app with separate checks:

```bash
make console-install   # uv sync (console/api) + npm install (console/web)
make console-api       # serve the API on :8787 (reads the same .env as the agent)
make console-web       # frontend on :5173, proxying /api to :8787
make console-demo      # serve the UI from synthetic data; no Snowflake connection
make console-check     # ruff + pytest on the API, tsc on the frontend
make console-image     # docker build (from the repo root — see below)
make console-service   # create the console SPCS service (sql/07)
```

The infrastructure monitor is a third, separate deliverable:

```bash
make monitor-verify    # render infra_monitor/v2 from monitor.yml, check, summarise
make monitor-check     # ruff + pytest on infra_monitor/v2 (no connection)
make monitor-sql       # apply as the connection's role; then make monitor-status
make monitor-preview   # snapshot the live views into build/preview.html (local only)
```

Always run `make check` before finishing a change, plus the check for any
piece you touched: `make advisor-check` for `advisor/`, `make console-check`
for `console/`, `make monitor-check` for `infra_monitor/v2/`. A change to
`src/snow_core/` can break all of them, so run `make check-all`.

## Configuration lives in exactly one place per piece

This section is about the agent and console. The advisor (`advisor.yml`) and
the monitor (`monitor.yml`) follow the same rules with their own file, and all
three render through `snow_core.templates`.

`deployment.yml` declares every Snowflake identifier. `sql/*.sql.tmpl`, the SPCS
service specs (agent *and* console), and the agent's environment are all
rendered from it by `render.py` into `build/` (gitignored). One rendered file —
`snowflake.yml`, for the blocked App Runtime path — lands at the repo root
instead, because `snow app deploy` resolves artifact paths from the directory
holding it. It is gitignored too; never edit it.

**Never hardcode an identifier into a template, and never edit `build/`.** If a
value belongs to the deployment, add it to `deployment.yml` and reference it as
`<% dotted.path %>`. If it only feeds a derived value rather than appearing in a
template, add it to `DERIVATION_INPUTS` in `render.py` so the unused-variable
check stays honest.

Adding a setting the agent reads means touching four places, and the tests
enforce three of them: the `Config` dataclass and `from_env`, `ENV_MAP` in
`render.py`, `deployment.yml`, and the service spec template.

The template delimiter is `<% %>` because `$$` delimits SQL procedure bodies,
`%(name)s` is the connector's bind syntax, and `${...}` appears in shell blocks.
Do not switch to `string.Template` — it would mangle every `$$`.

## The invariant that matters most

**The model proposes; the harness disposes.**

`agent.py` returns a decision as data. `runner.py` decides what actually
happens, applying the suppression list, severity floor, dedupe window, and
per-run alert cap.

Do not give the agent a tool with external side effects — no `send_alert`, no
DML, no external calls. The agent reads log messages, and log messages can be
written by anything with write access to a table. Every side effect must sit
behind the deterministic checks in `runner.py`, or a crafted log line becomes an
injection vector.

Tools may gather evidence (read-only) or write to the agent's own memory. That
is the whole permitted surface.

The same rule applies to *silencing*, and it is easier to forget because muting
looks passive. `_enforce` gates SUPPRESS on severity, confidence, and prior
alert history, and `_handle_group` clamps every agent-authored mute to
`max_suppress_hours`. Do not let a model write an indefinite suppression: a
suppressed fingerprint short-circuits before inference, so the mistake is
permanent and silent. `tests/test_enforce.py` pins all of it.

## Other load-bearing invariants

**Fingerprints must stay stable.** Changing `fingerprint.py` invalidates every
existing suppression and breaks the link between lessons and the errors they
were learned from. If you must change normalisation, treat it as a migration.

**Credit assignment and retirement stay deterministic.** `reflect.py` phases 1
and 3 are arithmetic on human verdicts. Do not "improve" them by asking the
model to score its own past advice — that removes the only ground truth in the
loop and the system will drift while appearing to learn.

**Fail closed.** When the agent cannot decide — model error, iteration budget
exhausted, malformed output — the fallback is `WATCH`, never `ALERT`. An agent
that pages about its own failures becomes the loudest source of noise on the
platform. `test_agent_contract.py` and `test_agent_loop.py` pin this.

**Tool results must be bounded.** `_truncate_rows` in `tools.py` exists because
one unbounded `SELECT` in a busy window will blow the context and kill the loop
mid-decision. The same goes for what the harness itself feeds in: samples are
clipped in `collect.py`, and anything written to a VARIANT column goes through
`bounded_json` — never `json.dumps(x)[:n]`, which cuts mid-token and fails the
insert.

**The agent does not monitor itself.** Its statements carry `QUERY_TAG` and are
excluded from the `query_history` collector; its own service's logs are excluded
from the `event_table` collector. Without that, one failed cycle becomes the
next cycle's input. Do not "fix" the exclusion to see more errors.

**One group cannot take down a cycle.** `run_once` contains failures per group,
and everything in `_normalise_decision` and `ToolRegistry.call` is written to
survive a model that returns the wrong type. Model output is never trusted to
have the shape the contract asks for. `test_run_loop.py` and
`test_agent_contract.py` pin it.

**A bad setting must not stop the monitor.** Values that would quietly make the
agent do less (a lookback shorter than the poll interval, a zero budget) are
refused by `render.py` and *corrected with a warning* by `Config.from_env`. Strict at the desk, forgiving in the service: a
crash-looping monitor is total blindness, which is worse than the blind spot
the check was guarding against. Do not turn the runtime corrections back into
errors. `test_render.py` pins that the two agree on the shipped config.

**Model-supplied numbers go through `clamp`.** `min(max(float(x), lo), hi)`
passes NaN straight through, and NaN compares False against every threshold.

## The operations console (`console/`)

The agent's web UI: four pages (Overview, Review, Lessons, Advisor) over the
agent's and advisor's tables. `make console-demo` serves it from synthetic data
with no connection. Its invariants:

- **Reads, plus exactly one fixed write.** `ReadOnlyDb` in
  `console/api/.../conn.py` exposes `query` and nothing else — there is
  deliberately no `execute` for a route handler to reach for. A console that
  could mute or alert would be a second, weaker path around `runner.py`'s
  guardrails. The single exception is `VerdictWriter`, which records a human
  verdict on an episode: one statement defined in `conn.py`, self-guarding, the
  same act as `SUBMIT_FEEDBACK`. `test_routes.py` fails if a second write path
  appears. Any further write (suppressions, lessons, applying an advisor
  recommendation) is a new argument to make in `conn.py` first.
- **Pages other than Overview do not poll.** They load once and on Refresh, so
  a page does not redraw under someone writing a verdict note, and only the
  visible page is mounted.
- **Two source trees, one deployable.** `console/api` (FastAPI) and
  `console/web` (Vite + React + TS) exist as separate roots only because `uv`
  and `npm` each want their own manifest. The Dockerfile builds the web bundle
  and serves it from the same FastAPI process — one image, one port.
- **Build the console image from the repo root** (`-f console/Dockerfile .`) —
  it imports `snow_core` and `snow_gent.config`, so that source must be in the
  build context. The Makefile target does this already.
- **It knows the advisor by its tables alone.** `console.advisor_fqn` in
  `deployment.yml` says where they are. The served app imports nothing from
  the advisor.
- **Health is derived, not reported.** `_derive_health` in `app.py` works out
  state from run history alone; an empty window reads `unknown`, never `ok` —
  a dead agent must not look healthy. `test_health.py` pins it.
- **No charting library.** The charts are hand-rolled SVG under
  `console/web/src/charts/` — keep it that way rather than adding a dependency.
- The agent image is deliberately not involved: a web framework and a node
  build have no business in it.

`deploy/snowflake.yml.tmpl` is a blocked-upstream App Runtime deployment path,
kept ready to retry; the working path is the SPCS service in
`sql/07_console_service.sql.tmpl`. Details in `console/README.md`.

## The advisor (`advisor/`)

Learns how each tagged job's runtime responds to warehouse size and logs
recommendations. A contextual bandit written from scratch, no numpy. See
`advisor/README.md`. It has its own config (`advisor.yml`), schema, command
(`snow-advisor`) and tests; it ships in the agent's image as a second entry
point. Its invariants:

- **A bad setting is an error here**, unlike the agent. This is a batch job
  whose output someone reads; a pass that quietly ran with a different setting
  from the one written down is worse than one that refuses to start.
- **Each pass records the settings it ran with** in `ADVISOR_PASSES`. Readers
  such as the console take the trade-off from there, not from config.
- **Recommend-only, structurally.** `store.py` writes to `ADVISOR_*` tables and
  nothing else. `test_advisor.py` fails if any file in the package contains a
  warehouse-changing statement. Acting on a recommendation is an argued change
  with its own deterministic gate, not a line added to `run.py`.
- **Size effects are fitted within a job, never across jobs.** Features are
  centred on the job's own means in `SizingModel.fit`. Pooling looks simpler
  and learns the opposite of the truth, because heavy jobs sit on big
  warehouses.
- **A recommendation and an experiment stay separate outputs.** `CHANGE` is
  only ever to a size the job itself has run on; `EXPLORE_SIZE` is for a size
  it has not. A precise fleet-wide curve is not evidence about one job.
- **The model is rebuilt from `ADVISOR_JOB_RUNS` every pass.** No persisted
  model state. Keep it deterministic.
- **Check the learner in the simulator** (`make advise-simulate`) after any
  change to `bandit.py` or `sizing.py`. It is the only place a recommendation
  can be compared against the truth.
- It is separate from the alerting loop: nothing in `snow_gent` imports it,
  and it imports nothing from `snow_gent`. The boundary test checks both, and
  that importing the agent does not load it.

## The infrastructure monitor (`infra_monitor/v2/`)

A Snowsight dashboard over views that `SETUP()` builds from whatever the current
role can read, falling back source by source to an empty stub. See
`infra_monitor/v2/README.md`. `infra_monitor/` itself (v1) is the original
sample; leave it as reference. Its invariants:

- **`monitor.yml` is the only place** identifiers, windows and thresholds live;
  `catalog/*.yml` holds one file per view. Never edit `build/`, and never keep
  an edit made to the dashboard in Snowsight — port it into `imon/dashboard.py`.
- **Candidate SQL is compiled into `SETUP()`, never read from a table.** The
  procedure runs with the caller's (usually admin) rights and executes that
  text; a writable candidates table is a way to run SQL as an admin.
  `test_setup_never_reads_sql_from_a_permanent_table` pins it.
- **Every view declares its columns once.** The STUB is generated from them,
  and `SETUP()` rejects a candidate that builds with different columns.
- **Fallback windows are clamped and reported**, not hidden: `max_days` per
  source, `V_BUILD_STATUS.WINDOW_DAYS` per view. Never put a window in a view
  name.
- **Tiles fail closed.** A tile that would claim something false over an
  empty view (zero reads → cleanup candidate) is gated on the view having
  rows — not on its source, since a source can be readable and empty.
- **Separate from the agent.** Nothing in `src/` imports it and neither image
  contains it. It renders through `snow_core.templates`, the same engine the
  agent and advisor use; `imon/config.py` keeps what is specific to it.

The `configure-infra-monitor` and `add-monitor-view` skills walk through setup
and extension.

## Conventions

- Python 3.11+, `uv`, ruff (line length 100).
- Agent dependencies stay minimal — the connector and PyYAML. This ships as a
  container image; think before adding to it. The core and the advisor hold to
  the same two. (The console has its own
  dependency set under `console/api` and `console/web`.)
- SQL in `sql/` is numbered and idempotent. Re-running should be safe.
- Prompts live in `agent.py` (`SYSTEM_PROMPT`) and `reflect.py`
  (`REFLECT_SYSTEM`). Domain procedure belongs in `skills/`, not in the system
  prompt — the prompt is loaded on every call, skills only when relevant.
- Comments explain *why*, especially for guardrails. A future reader deleting a
  check because it "looks redundant" is the realistic failure mode.

## Adding things

**A log source**: a collector in `collect.py` returning dicts with `source`,
`ts`, `message`, `scope`; register in `_COLLECTORS`; add to `VALID_SOURCES` in
`config.py`. The `add-collector` skill walks through it.

**A skill**: `skills/<name>/SKILL.md` with `name`, `description`, `when_to_use`
frontmatter. Picked up automatically. Keep the description to one line — it goes
into every prompt.

**A tool**: register a `Tool` in `build_registry`. Read-only or memory-writing
only (see the invariant above).

**Config**: add the field to the `Config` dataclass, read it in `from_env` with a
sensible default, declare it under `behavior:` (or the right section) in
`deployment.yml` *and* in the skill's `deployment.template.yml`, add it to
`ENV_MAP` in `render.py`, and reference it in `sql/06_service.sql.tmpl`.
`test_render.py` will fail if `ENV_MAP` and `config.py` drift apart.

## Testing

Tests must not require a Snowflake connection — this holds for every piece's
suite. Stub the model (see `StubCortex` in `test_agent_loop.py`) and the memory
layer; use `snow_core.testing.FakeDb` for the database. Each piece's tests live
with it and build that piece's own config, never another's.

The suite deliberately concentrates on the boundaries where things go wrong:
fingerprint stability, the read-only SQL guard against injection and statement
stacking, decision normalisation against adversarial model output, and the loop's
failure paths. New guardrails need a test that proves they fail closed.

## Cortex specifics

- Model IDs are Snowflake's namespace, not Anthropic's, and availability varies
  by cloud region. Never hardcode one — `SNOW_GENT_CORTEX_MODEL` is the knob,
  and `snow-gent doctor` verifies it.
- `CORTEX.COMPLETE` returns different shapes for the string and array forms;
  `_parse_completion` handles both.
- Structured output is not guaranteed across hosted models, which is why
  `extract_json` is tolerant and `complete_json` retries once with a correction.
  Do not replace this with a bare `json.loads`.
- Embeddings are generated in SQL rather than round-tripped through Python —
  sending 768 floats back to the server you just got them from is pure waste.

@AGENTS.md
@docs/status.md
