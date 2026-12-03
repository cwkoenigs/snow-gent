# Architecture

## Configuration flow

```
deployment.yml  ──▶  render.py  ──┬──▶ build/sql/*.sql      (applied by make sql)
(single source        (validate,  ├──▶ build/sql/06_...sql  (the SPCS service spec)
 of truth)             derive,    └──▶ build/agent.env      (local runs)
                       substitute)
```

Every Snowflake identifier is declared once. The renderer validates the file,
computes derived values (`agent.fqn`, the fully-qualified event table, the
lowercased registry URL, the CSV and SQL-list forms of the recipient list), and
substitutes `<% dotted.path %>` tokens. An unknown token is a hard error, so a
typo cannot render into production SQL.

Because the service spec and `build/agent.env` come from the same variables, a
local `make run-once` and the deployed service read identical settings — a
property `test_render.py` asserts rather than assumes.

## Control flow of one cycle

```
serve loop (server.py)
  └─ Runner.run_once (runner.py)
       ├─ collect (collect.py) ──────────── deterministic
       │    event_table / query_history / task_history
       │    → normalise → fingerprint → group → rank by volume
       │
       ├─ for each group (at most MAX_GROUPS_PER_RUN reach the model):
       │    ├─ suppressed? ──▶ count it, record episode, skip inference
       │    ├─ TriageAgent.triage (agent.py) ─ the tool loop
       │    │     brief ─▶ Cortex ─▶ tool ─▶ observation ─▶ … ─▶ decision
       │    ├─ upsert FINGERPRINT_STATS ──── after triage, so history is prior
       │    ├─ _enforce (runner.py) ──────── deterministic guardrails
       │    ├─ record EPISODES + AGENT_TRACE
       │    └─ Notifier.send (notify.py) if ALERTED
       │
       └─ finalise AGENT_RUNS

reflect (reflect.py) — separate, slower cadence
  ├─ credit assignment  (deterministic)
  ├─ distillation       (inferential)
  └─ retirement         (deterministic)
```

Four properties of the cycle are easy to break without noticing:

- **The window covers gaps.** A cycle normally reads the last
  `lookback_minutes`. If the last successful cycle's window ended longer ago
  than that — a slow cycle, a failed one, a restart — the window reaches back to
  it, up to six hours. Only an `OK` run moves that watermark.
- **Failure is contained per group.** A group whose triage or bookkeeping raises
  is recorded on the run and skipped. Three in a row abort the cycle, because
  that pattern is a dead connection rather than a bad record.
- **The group cap bounds inference, not attention.** Suppressed groups are
  handled without the model and do not spend the cap. They are usually the
  loudest, so counting them would let silenced noise crowd out new failures.
- **The agent does not read its own output.** Its statements carry a query tag
  and are left out of the `query_history` collector; its service's logs are left
  out of the `event_table` collector. Its own health is `AGENT_RUNS` and the
  console, not a page it sends about itself.

## Why the work is split this way

The expensive, unreliable part (inference) is bracketed on both sides by cheap,
reliable parts.

**Before inference** the collector reduces thousands of log lines to a handful of
fingerprinted groups. Doing this with the model would be slower, more expensive,
and less stable — and stability matters enormously here, because a fingerprint
that drifts between runs means suppressions stop matching and learned lessons
stop applying.

**After inference** the runner decides what actually happens — in both
directions. Alerting is gated by the severity floor, the dedupe window, and the
per-run cap; suppressing is gated by severity, confidence, and whether the
signature has ever paged, and every agent-authored mute is clamped to
`behavior.max_suppress_hours`. The asymmetry people miss is that muting is the
more dangerous of the two: it is silent, and a suppressed fingerprint never
reaches the model again, so the mistake cannot correct itself.

This is a security boundary, not a style preference. The agent reads log messages, and log messages
can be written by anything with write access to a table. If sending mail were a
tool, a crafted log line would be an alert-injection vector. Because the decision
is returned as data and the harness applies the caps, the worst a hostile log
line can do is get itself classified wrongly.

## How the repo is divided

```
src/snow_core/        shared by everything below; knows about none of it
src/snow_gent/        the agent        deployment.yml         OBSERVABILITY.SNOW_GENT
advisor/              the advisor      advisor/advisor.yml    OBSERVABILITY.ADVISOR
infra_monitor/v2/     the monitor      monitor.yml            INFRA_MONITOR.CORE
console/              the UI           (the agent's)          reads the others' tables
```

Core imports none of the pieces; each piece imports core and no other piece.
`tests/test_boundaries.py` parses every import to hold that line. The rest of
this document is about the agent.

`snow_core` holds three things: `templates` (the `<% %>` engine every renderer
uses), `env` (typed settings readers and `.env` loading), and `db` (the
connection, a thin query wrapper, and the read-only SQL guard).

## Module map

| Module | Responsibility | Model involved? |
|---|---|---|
| `render.py` | `deployment.yml` → SQL, service spec, agent env. Validates and derives. | No |
| `config.py` | Environment → validated `Config`. Corrects what would quietly disable it. | No |
| `snow_core/db.py` | Connection (SPCS OAuth / key-pair / password) + the read-only SQL guard | No |
| `cortex.py` | `CORTEX.COMPLETE`, embeddings, tolerant JSON extraction | — |
| `fingerprint.py` | Error normalisation and stable signatures | No |
| `collect.py` | Source queries, grouping, windowing | No |
| `skills.py` | Frontmatter catalogue + on-demand bodies | No |
| `memory.py` | Lesson retrieval/writing, fingerprint stats, suppressions, episodes | Embeddings |
| `tools.py` | The agent's tool surface and dispatch | — |
| `agent.py` | The triage loop and decision normalisation | Yes |
| `runner.py` | Orchestration and guardrail enforcement | No |
| `notify.py` | Email delivery and alert formatting | No |
| `reflect.py` | Credit assignment, distillation, retirement | Partly |
| `server.py` | Health endpoint and the service loop | No |

## Data model

Operational state (`sql/01`):

- **`AGENT_RUNS`** — one row per cycle, with counts and status.
- **`AGENT_TRACE`** — every prompt, tool call, and result. The audit surface;
  a decision can be fully reconstructed from it.
- **`EPISODES`** — one triage decision. The unit of learning.
- **`FEEDBACK`** — human verdicts. The only human input the loop needs.
- **`ALERTS`** — every send, including dry-run and failed ones, so the record of
  what *would* have paged survives independently of any mailbox.
- **`SUPPRESSIONS`** — hard mutes, checked before inference.

Memory (`sql/02`):

- **`LESSONS`** — distilled guidance with a 768-dim embedding and a win/loss
  record. `LESSONS_SCORED` exposes the smoothed effective confidence that
  retrieval filters on.
- **`FINGERPRINT_STATS`** — deterministic frequency and recency priors.

Views: `EPISODE_REVIEW` (what did it decide, was it right) and `AGENT_SCORECARD`
(precision over time).

## Authentication

Inside SPCS, Snowflake mounts a short-lived OAuth token at
`/snowflake/session/token`. The container authenticates as the service's owner
role and holds no secret of its own — nothing to rotate, nothing to leak.

The connection is re-established each cycle rather than held open. That token
rotates on disk, and a long-held connection eventually fails in a way that is
tedious to recover from; reconnecting picks up the fresh token for free.

Locally, `snow_core/db.py` falls back to key-pair (preferred) or password auth.

## Privilege model

`SNOW_GENT_ROLE` gets exactly two capability classes:

- **Read-only** on telemetry — `MONITOR ON ACCOUNT`, `SELECT` on the event
  table, `SNOWFLAKE.CORTEX_USER`.
- **Read/write** on its own schema only.

It has no write access to anything it monitors. Combined with the SQL validator
in `snow_core/db.py`, model-authored SQL is constrained twice: by what the statement is
allowed to be, and by what the role could do even if the validator were bypassed.

## Extending it

**A new log source** — add a collector to `collect.py` returning dicts with
`source`, `ts`, `message`, and `scope`, register it in `_COLLECTORS`, and add the
name to `VALID_SOURCES` in `config.py` and to the validator in `render.py`.
Grouping and everything downstream is source-agnostic. The `add-collector` skill
walks through it.

**A second environment** — copy `deployment.yml`, suffix every account-level
identifier, and render with `--vars deployment.dev.yml --out build-dev`. No code
or template changes.

**A new skill** — drop a `skills/<name>/SKILL.md` with `name`, `description`, and
`when_to_use` frontmatter. It appears in the catalogue on next start. No code
change.

**A new tool** — register a `Tool` in `build_registry`. Keep it read-only or
memory-writing; anything with external side effects belongs in the runner, behind
guardrails.

**A new alert channel** — implement alongside `Notifier`. External destinations
need an external access integration (commented scaffolding in `sql/05`) and will
give up the "no egress" property, which is worth weighing.
