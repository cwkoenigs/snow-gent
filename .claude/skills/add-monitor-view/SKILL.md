---
name: add-monitor-view
description: Add a monitored view to infra_monitor v2 — one catalog file, a dashboard tile, and the checks that keep them in step.
when_to_use: >
  Monitoring something new in infra_monitor v2 (a cost, health or security
  signal), or giving an existing monitor view a better or a fallback source.
---

# Adding a monitor view

A view is one file in `infra_monitor/v2/catalog/`. It declares its columns once
and lists candidate sources best-first. `SETUP()` keeps the first candidate that
builds *and* has those columns. If none does, it uses a STUB generated from the
columns, so the dashboard always gets a result of the right shape. Everything
downstream (the procedure, the build log, the dashboard checks) is driven from
that file.

## Steps

1. **Write `catalog/<order>_<name>.yml`:**

   ```yaml
   name: V_LOGIN_FAILURES          # V_ + uppercase; no window in the name
   order: 90                       # after every view its SQL reads
   purpose: Failed logins per user per day (security).
   window: windows.login_days      # only if it is history; omit otherwise
   columns:                        # the contract every candidate must meet
     - {name: DAY, type: DATE}
     - {name: USER_NAME, type: STRING}
     - {name: FAILURES, type: NUMBER}
   candidates:                     # best first; never declare STUB
     - source: ACCOUNT_USAGE
       max_days: 365               # what this source can serve
       sql: |
         SELECT TO_DATE(EVENT_TIMESTAMP) AS DAY, USER_NAME, COUNT(*) AS FAILURES
         FROM SNOWFLAKE.ACCOUNT_USAGE.LOGIN_HISTORY
         WHERE IS_SUCCESS = 'NO'
           AND EVENT_TIMESTAMP >= DATEADD(day, -<% window_days %>, CURRENT_TIMESTAMP())
         GROUP BY 1, 2
   ```

   Candidate SQL is one query: it starts with `SELECT` or `WITH`, and contains
   no `;` and no `$$`. Use `{DB}` only in `INFO_SCHEMA_PER_DB` candidates;
   `SETUP()` fills it once per readable database. Use `<% window_days %>` for
   the window and `<% monitor.fqn %>` to read another monitor view. The loader
   refuses anything else, with the file and the reason.

   Quote any type with a comma: `type: 'NUMBER(38,9)'`. In a YAML flow
   mapping, a bare comma starts a new key.

2. **Choose sources, best first.**

   | Source | Use for |
   |---|---|
   | `ACCOUNT_USAGE` | Account-wide, long retention. First choice for a monitor. |
   | `INFO_SCHEMA_PER_DB` | Only the databases the role can use. Union built by `SETUP()`. |
   | `INFO_SCHEMA_FUNCTION` | Session table functions (`QUERY_HISTORY(...)` etc.). Short retention. |
   | `DERIVED` | Computed from an earlier monitor view. |

   This is the opposite of the agent's `add-collector` advice. The agent pages,
   so ACCOUNT_USAGE's ~45-minute lag makes it useless there. The monitor is a
   survey: completeness and history matter, and latency does not.

   Set `max_days` on any source that keeps less history than the window. The
   effective window is clamped to it and reported in
   `V_BUILD_STATUS.WINDOW_DAYS`. If you leave `max_days` off a short-retention
   source, the probe fails and the view drops to a STUB.

   Every candidate must return exactly the declared column names. `SETUP()`
   checks against `INFORMATION_SCHEMA.COLUMNS` and falls through if they differ.

3. **New setting?** Add it to `monitor.yml` and, if it is an identifier or a
   number, validate it in `imon/config.py`. The build fails on a key nothing
   reads, so a typo cannot hide.

4. **Add the tile** in `imon/dashboard.py`: a datasource reading `{s}V_NAME`,
   a tile, and a position in a tab. The build checks that every view the
   dashboard reads is one the catalog builds. It also checks that every tile has
   a datasource and a position, and that no datasource is orphaned.

5. **Fail closed in the tile.** Ask what the tile says when the view is empty.
   If an empty view makes it claim something false, gate the tile on the view
   having any rows, so it shows nothing instead (see `ds-unused`). For example,
   "zero reads, so it's a cleanup candidate" is false when there is no access
   history. Gate on the data, not on `V_BUILD_STATUS`: a source can be readable
   and still empty. `ACCESS_HISTORY` is like that on an edition that does not
   populate it.

6. **Check, then read:**

   ```bash
   make monitor-check     # lint + tests, no connection
   make monitor-verify    # find the new view's line: its source chain and windows
   ```

   Add a test if the view carries a guarantee, such as a fail-closed tile or a
   clamped window. Then break the code it guards and watch the test fail.

7. **Apply and confirm:** `make monitor-sql CONN=<conn>`, then
   `make monitor-status CONN=<conn>` and check the new view's row. If it landed
   on a fallback, `FALLBACK_REASONS` says why each better source failed.

## Choosing columns

Column names are the contract. The dashboard selects by name, and `SETUP()`
compares names (sorted), not positions or types. `NUMBER(38,0)` against
`NUMBER(38,9)` is not worth falling back to an empty stub over. Declare the
type a STUB should carry.

## What not to do

- Do not name a view after its window (`_7D`, `_30D`). The window is
  configurable and the name would lie. v1's `V_TASK_RUNS_7D` was renamed for
  this reason.
- Do not put candidate SQL anywhere `SETUP()` reads at run time. It runs with
  the caller's rights and executes that text, so a table of candidates is a way
  to run SQL as an admin. Candidates live in `catalog/` and are compiled in.
- Do not declare `V_OBJECT_INVENTORY` or `V_BUILD_STATUS`. `SETUP()` builds those
  itself from the catalog views.
