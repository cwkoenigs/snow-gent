# snow-gent

snow-gent is tooling for operating a Snowflake account: an agent that triages the account's errors with Cortex and emails the on-call, an advisor that recommends a warehouse size for each tagged job, an infrastructure monitor shown as a Snowsight dashboard, and a web console for reviewing the agent's decisions. The four pieces share one repo and a small core (`src/snow_core/`), and each has its own folder, config file and Snowflake schema.

## Uses

- Snowflake — the account every piece is deployed into and observes; each piece keeps its tables and views in its own schema (by default `OBSERVABILITY.SNOW_GENT`, `OBSERVABILITY.ADVISOR` and `INFRA_MONITOR.CORE`).
- Snowpark Container Services — runs the agent and the console as services on one compute pool, from images pushed to a Snowflake image repository.
- Snowflake Cortex — `COMPLETE` for the agent's triage and lesson distillation, `EMBED_TEXT_768` for the embeddings in its memory.
- Snowflake event table — the logs the agent reads (`OBSERVABILITY.TELEMETRY.EVENTS` by default).
- `INFORMATION_SCHEMA` — the agent's failed-query and failed-task collectors (the `QUERY_HISTORY` and `TASK_HISTORY` table functions), and the monitor's fallback source when it cannot read `ACCOUNT_USAGE`.
- `SNOWFLAKE.ACCOUNT_USAGE` — the advisor's job runs and project footprint (`QUERY_HISTORY`, `ACCESS_HISTORY`), and the monitor's preferred source for inventory, cost, storage, tasks, users and grants.
- Snowflake email notification integration — sends the agent's alerts through `SYSTEM$SEND_EMAIL`.
- Snowflake tasks — the monitor's daily rebuild (`REBUILD_DAILY`), off by default.
- Snowsight — hosts the monitor's dashboard, uploaded to a workspace as `infra_monitor.dash`.
- Snowflake CLI (`snow`) — applies each piece's rendered SQL and reads service status and logs.
- Python 3.11 or later — the language of the agent, the advisor, the monitor and the console's API (`pyproject.toml`).
- uv — makes the environment and installs from `uv.lock` (`make install`, `make console-install`).
- npm (Node.js) — installs the console's web front end, which Vite builds (`console/web/package.json`, `npm ci` in `console/Dockerfile`).
- Claude Code — the repo ships skills for it in `.claude/skills/` (`add-collector`, `add-monitor-view`, `configure-deployment`, `configure-infra-monitor`), and `CLAUDE.md` is its guide to the code.
- Docker — builds the agent and console images (`linux/amd64`) before they are pushed to the image repository.
- Snowflake App Runtime — a second way to deploy the console (`snow app deploy`); blocked upstream and not in use.

## Not used

- git — used, as every repo uses it, and named in the commands `.claude/settings.json` allows. It is a tool, not a platform, a service or a repo this project depends on.
- pip — named in `console/README.md` as what Snowflake's App Runtime builder runs by itself, and fails on (`pip: not found`). The project installs with uv.
- Just — the word "just" in comments (`console/Dockerfile`, `console/api/snow_gent_console/app.py`), not the command runner. The repo uses `make`.

<!-- miki:pages:start -->
## Pages

Every file in `docs/`, written by `miki index`. Do not edit this list.

- [Status](status.md)
- [Architecture](architecture.md)
- [The learning loop](learning-loop.md)
- [Log](log.md)
- [Operations](operations.md)

### adr

- [NNN. A short name for the decision](adr/000-template.md)
<!-- miki:pages:end -->
