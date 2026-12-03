# snow-gent console

The agent's web UI. Four pages, each answering one question from the agent's
own state tables rather than from the agent itself, so it still works when the
service is the problem.

| Page | Question | Writes? |
|---|---|---|
| **Overview** | Is it running, and is it keeping up? | No |
| **Review** | Were its decisions right? | One thing: a verdict |
| **Lessons** | What has it learned, and how has each lesson held up? | No |
| **Advisor** | What does each project touch, and what should its jobs run on? | No |

```
console/
├── api/     FastAPI over the agent's and advisor's tables
└── web/     Vite + React + TypeScript, hand-rolled SVG charts
```

To look at it without an account:

```bash
make console-install
make console-demo         # http://localhost:8787, synthetic data, no connection
```

Demo mode says DEMO.SYNTHETIC in the header. Its advisor rows are produced by
the real sizing model over a simulated fleet, not written by hand.

## It reads, plus exactly one fixed write

The agent's central invariant is *the model proposes; the harness disposes* —
every side effect sits behind the deterministic checks in `runner.py`. A
dashboard that could mute a fingerprint or fire an alert would be a second,
weaker path around those checks.

So `ReadOnlyDb` in `conn.py` exposes `query` and nothing else. There is no
`execute` on the console's database handle for a future "just one small
UPDATE" to reach for.

The one exception is a human verdict on an episode, through `VerdictWriter` in
the same file. It was argued for, not slipped in:

- Verdicts are the only thing a human was ever meant to write, and the agent
  does not improve without them. Asking reviewers to run SQL meant they did not.
- It is the same act as the `SUBMIT_FEEDBACK` call in every alert email, and
  `reflect.py` already treats it as ground truth.
- It is one statement, defined in `conn.py`, with no SQL from a caller. The
  statement itself refuses an episode that does not exist or already has a
  verdict.
- It cannot alert and cannot mute directly. A `NOISE` verdict on an alert leads
  to a 7-day mute only through the reflection pass, as it does any other way.
  The Review page says so before the verdict is submitted.

On the public SPCS endpoint the verdict is attributed to the signed-in user,
taken from the `Sf-Context-Current-User` header that Snowflake's ingress sets.

Anything further — editing a suppression, changing a lesson, applying an
advisor recommendation — is a separate argument. `tests/test_routes.py` fails
if a second write path appears.

## Two source trees, one deployable

`console/api` and `console/web` are build inputs, not separate services. The
Dockerfile compiles the React bundle in a node stage and serves it as static
files from the same FastAPI process that answers `/api`, so what ships is one
image on one port.

The split exists because `uv` wants a `pyproject.toml` at its root and `npm`
wants a `package.json` at its root. That is all it is.

## Deploying it

The console runs **inside Snowflake** as an SPCS service, the same mechanism
the agent uses:

```bash
make console-image        # docker build (linux/amd64, from the repo root)
make console-push         # push to the account's image repository
make console-service      # render + create the service
make console-url          # the public endpoint
make console-status       # service status
make console-service-logs # container logs
```

The service has a **public endpoint**, so Snowflake puts its own login in front
of a URL the team can open. `sql/07_console_service.sql.tmpl` is rendered from
`deployment.yml` like every other identifier in this repo.

Build from the repo root, not from `console/` — the console imports
`snow_gent`, so the agent's source has to be in the build context. The Makefile
target already does this (`-f console/Dockerfile .`).

### Why not `snow app deploy`?

App Runtime was the first attempt and is written up in
`deploy/snowflake.yml.tmpl`, kept ready to retry. It is blocked upstream, not
by anything in this repo:

- The builder is a **framework auto-detector**, not a Docker build. It walks a
  fixed list (`python:{django,flask,fastapi,gradio,streamlit}`,
  `node:{generic,express,react,vite,nextjs}`) and generates the install and
  build commands itself. A Dockerfile is only ever read for its `EXPOSE` port.
- With the bundle reshaped as a flat FastAPI project, detection succeeds:
  `Project detected and validated framework=fastapi`.
- It then runs its own generated `pip install -r requirements.txt` and dies on
  `sh: pip: not found` inside Snowflake's builder image.

That last step is a defect in a first-party builder template. Retry with:

```bash
snow app bundle           # assembles output/bundle locally, no connection
make console-deploy       # snow app deploy
```

### Privileges differ between the two paths

An SPCS container authenticates with the OAuth token mounted at
`/snowflake/session/token`, which carries the **service owner's** role
(`SNOW_GENT_ROLE`) — not the role of whoever opened the page. So every viewer
reads the state tables through that one role, and Snowflake's login on the
public endpoint controls who gets that far.

That is weaker than App Runtime's `execute_as_caller`, where each viewer's own
grants apply. It is acceptable only because the console cannot write: `conn.py`
exposes `query` and has no `execute`. If that ever changes, this trade needs
revisiting.

### Configuration still lives in exactly one place

`snowflake.yml` is **generated** from `deployment.yml` by `make render`, like
the SQL and the service spec. Do not edit it. It is the one rendered file that
sits at the repo root rather than under `build/`, because `snow app deploy`
resolves artifact paths from the directory that holds it — see `render_all`.

The `snowflake-app` entity has no `env:` block the way an SPCS service spec
does, so the container's settings ride along as `build/agent.env` — the same
file `make run-once` reads locally, rendered from the same `ENV_MAP`. Local and
deployed cannot drift apart without the render step noticing.

### Caller privileges

`execute_as_caller: true` means queries run as **whoever opened the console**,
not as a shared service role. There is no shared credential in the deployment,
and Snowflake's RBAC decides who sees what. The tradeoff: a viewer needs SELECT
on `OBSERVABILITY.SNOW_GENT` in their own right.

## Running it locally

```bash
make console-install      # uv sync + npm install
make console-api          # API on :8787
make console-web          # frontend on :5173, proxying /api to :8787
```

Then open <http://localhost:5173> for hot reload while developing.

The API reads **the same environment as the agent** — the repo's `.env`, then
`build/agent.env`, with the same precedence. A working `make run-once` implies
a working console; there is no second set of credentials and no second config
format.

### Optional: the agent's own health endpoint

`server.py` exposes `/status` with process-level facts the tables cannot know
(uptime, the run counter as the process sees it). Point the console at it and
they appear in the header:

```bash
export SNOW_GENT_CONSOLE_AGENT_STATUS_URL=http://localhost:8080/status
```

Unset, the dashboard derives everything from `AGENT_RUNS` instead. The probe is
strictly additive — it has a two-second timeout and a swallowed error, because
a dashboard that stalls when the agent is unreachable is useless exactly when
it is needed.

## What it shows

### Review

Recent triage decisions, with what the agent concluded and why. Each can be
given a verdict in two steps: pick one, read what it will do, submit. Episodes
written every cycle by an active suppression are left out, since no decision
was made in them.

### Lessons

Every lesson with its kind, guidance, rationale, effective confidence, and
track record, plus how many verdicts are waiting for the next learning pass.
Read-only on purpose: a lesson is promoted or retired by verdicts on the
decisions that used it, and that arithmetic is the only ground truth in the
loop.

### Advisor

The sizing recommendations (changes, suggested trial runs, and the estimate at
every size for any job), the projects ranked by compute, and what a selected
project touches. There is no "apply" button. If `make advisor-sql` has not been
run the page says the advisor is not set up rather than showing an error.

The console knows the advisor only by where its tables are:
`console.advisor_fqn` in `deployment.yml`, rendered into the service as
`SNOW_GENT_CONSOLE_ADVISOR_FQN`. Unset, it assumes an `ADVISOR` schema in the
agent's database. Even the two sizing settings shown on the page are read from
the last pass, not from the advisor's configuration. See `advisor/README.md`.

### Overview

| Panel | Source | Reads |
|---|---|---|
| Status hero | `AGENT_RUNS` | seconds since the last cycle, health state and why |
| KPI row | `AGENT_RUNS` | cycles, alerts, average cycle, groups — each with a trend |
| Cycle duration | `AGENT_RUNS` | wall-clock per cycle against the poll-interval budget |
| Alerts sent | `AGENT_RUNS` | alerts per time bucket |
| Groups considered | `AGENT_RUNS` | distinct signatures triaged per cycle |
| Decisions by severity | `EPISODES` | severity × action — what it concluded, what the harness did |
| Failed cycles | `AGENT_RUNS` | cycles that raised, with the error |
| Alerts sent | `ALERTS` | notifications that actually left the account |
| Active suppressions | `SUPPRESSIONS` | what is muted, and what never expires |

Suppressions get their own panel deliberately. A muted fingerprint
short-circuits before inference, so it is invisible in every other panel on the
page — an operator looking at a quiet chart should be able to see how much of
that quiet was bought by muting.

## Health is derived, not reported

`_derive_health` works out state from run history alone: consecutive failures,
silence longer than three poll intervals, and cycles that outran their interval
(the same condition `server.py` warns about). An empty window reads `unknown`,
never `ok` — a dead agent that stopped writing rows must not look healthy.

`test_health.py` pins all of it. Like the agent's own suite it needs no
Snowflake connection.

## Notes on the charts

There is no charting library. The charts are a few hundred lines of SVG, which
is smaller than the dependency would be and keeps the repo's minimal-dependency
convention intact.

Three measures on three scales get three charts, never one plot with two
y-axes — the alignment of two scales is arbitrary and invents a correlation the
data does not contain. Colour follows the entity rather than its rank, so
changing the time window never repaints a series. Every chart has a table twin
behind **Show data tables**, and the hover layer enhances rather than gates:
nothing is readable only by pointing at it.

## Checks

```bash
make console-check        # ruff + pytest on the API, tsc on the frontend
```
