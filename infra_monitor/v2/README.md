# infra_monitor v2

A Snowflake infrastructure monitor (inventory, layers, freshness, cost, health
and security) as a Snowsight dashboard over self-adapting views.

v1 (`../setup_infra_monitor.sql`) introduced the key idea. A `SETUP()` procedure
checks what the current role can read and builds each view from the best source
available. It tries ACCOUNT_USAGE, then each database's INFORMATION_SCHEMA, then
session table functions, and falls back to an empty stub with the same columns,
so the dashboard never breaks. v2 keeps that idea and adds the repo's
conventions: one config file, rendered output, checks that need no connection,
and skills that discover rather than guess.

## Use it

```bash
make monitor-verify               # render from monitor.yml, check, print what will be built
make monitor-sql CONN=<conn>      # apply as the role you want to monitor AS
make monitor-status CONN=<conn>   # which source each view got, and the grant that would upgrade it
make monitor-check                # lint + tests; no connection needed
make monitor-preview CONN=<conn>  # run every tile's SQL, write build/preview.html, open it
```

Then put `build/infra_monitor.dash` in your Snowsight workspace and open it from
Projects » Workspaces (from the repo root):

```bash
# USER$.PUBLIC.DEFAULT$ is "My Workspace" of whoever runs this. Snowsight marks
# each folder with an empty .folder file; create one for a new folder.
touch /tmp/.folder
for f in /tmp/.folder "$PWD/infra_monitor/v2/build/infra_monitor.dash"; do
  snow sql -c <conn> -q "PUT 'file://$f' \
    'snow://workspace/USER\$.PUBLIC.DEFAULT\$/versions/head/infra_monitor/v2/' \
    AUTO_COMPRESS=FALSE OVERWRITE=TRUE"
done
```

Re-run the dashboard `PUT` after every render; Snowsight does not pick up a
rendered file by itself. Publishing it as an artifact for others is a
separate step in Snowsight (Publish artifact).

`monitor-preview` is for looking without leaving the terminal. It runs the
rendered dashboard's own SQL through `snow sql`, read-only, so a tile that is
wrong there is wrong in Snowsight too. A failed query shows up inside its tile,
and the other tiles still render. Every tile has a "Show data" table. The page
stays under `build/` (gitignored) because it holds user names and MFA status.
Charts load Vega from cdn.jsdelivr.net; without network access you still get
the tables.

To fit it to an account (roles, warehouses, layer rules from the real schema
names), run the `configure-infra-monitor` skill. To monitor something new, run
`add-monitor-view`.

## Layout

```
monitor.yml     the only place identifiers, windows and thresholds live
catalog/*.yml   one file per view: columns once, candidate sources best-first
sql/*.tmpl      schema, the SETUP() procedure, the build call, the optional task
imon/           render, verify and classify (python -m imon --help)
build/          rendered output; gitignored, never edited
```

## What changed from v1, and why

| v1 | v2 | Why it matters |
|---|---|---|
| `INFRA_MONITOR.CORE`, `COMPUTE_WH`, windows and admin roles written into the SQL | All in `monitor.yml` | Renaming or retuning is a one-line change |
| `SETUP()` ran SQL read from the `VIEW_CANDIDATES` table, with the caller's rights | Candidates are compiled into the procedure from `catalog/` | Anyone with INSERT on that table could run SQL as whoever called `SETUP()` next, usually an admin |
| Stubs written by hand; `V_STORAGE_BY_DATABASE` had none | Every view gets a stub generated from its declared columns | The fallback contract cannot drift |
| A candidate that built with the wrong columns counted as success | `SETUP()` compares columns with the catalog and falls through | Wrong columns would break every tile reading the view |
| A fallback silently covered fewer days (query health: 30 → 6) | Windows are clamped visibly; `V_BUILD_STATUS.WINDOW_DAYS` reports them | The tile title no longer overstates the data |
| "no readable databases" with no reason | The first refusal is recorded | You can tell which grant is missing |
| `V_BUILD_STATUS` showed the source | It also shows `IS_DEGRADED` and `TO_UPGRADE` (the grant that fixes it) | It works as an in-account doctor |
| Layer rules were generic regexes | `imon classify` fits them to `SHOW SCHEMAS` output offline | Rules match the account's real naming |
| Generator wrote to `/workspace/...`; Snowsight edits lived only in `.dash-parts/` | Writes to `build/`; the scorecard fix is ported into the generator | The generator and the dashboard agree |
| "No reads in 30 days" listed every table when ACCESS_HISTORY was unreadable or empty | That tile shows nothing unless there is usage data to judge by | It fails closed, including on editions where ACCESS_HISTORY is readable but empty |
| `V_TASK_RUNS_7D`, `V_OBJECT_USAGE_30D` | `V_TASK_RUNS`, `V_OBJECT_USAGE` | The window is configurable, so a name containing it would be wrong |

The `SETUP()` logic is otherwise v1's, unchanged, because that is the part that
has actually run against Snowflake. The v2 additions (column check,
temporary candidate table, `ADD COLUMN IF NOT EXISTS` upgrade) are checked
offline but **have not yet been run against an account**. The first
`make monitor-sql` is that test; read `make monitor-status` after it.

## Upgrading a v1 install

v2 installs into `INFRA_MONITOR.CORE` by default and upgrades v1 in place:
`BUILD_LOG` gains columns, and the views and `SETUP()` are replaced. Before you
apply:

- Move any `LAYER_RULES` rows with `IS_CUSTOM = TRUE` into `monitor.yml`. v2
  replaces that table on every apply.
- Move any `VIEW_CANDIDATES` rows with `IS_CUSTOM = TRUE` into `catalog/`. v2
  never reads that table.
- Afterwards, drop what v2 no longer uses once nothing else reads it:
  `VIEW_CANDIDATES`, `V_TASK_RUNS_7D`, `V_OBJECT_USAGE_30D`.

## Framework notes

This is the second project built on the pattern snow-gent started. Neither
imports the other. What they have in common as code now lives in
`src/snow_core`, which both import; what they have in common as a pattern is
below:

| Pattern | snow-gent | infra_monitor v2 |
|---|---|---|
| One config file → rendered SQL | `deployment.yml`, `src/snow_gent/render.py` | `monitor.yml`, `imon/config.py` |
| `<% %>` tokens, one pass, unknown token = error | `snow_core.templates` | `snow_core.templates` (the same code) |
| Dead-config check | hand-kept `DERIVATION_INPUTS` | `Values` records reads; no list to keep in step |
| Render, then read | the configure skill's grep steps | `imon verify` refuses to write `build/` on any problem |
| Doctor | `snow-gent doctor` (from outside) | `V_BUILD_STATUS` (inside the account) |
| Discover-first skill | `configure-deployment` | `configure-infra-monitor` |
| Extension recipe skill | `add-collector` | `add-monitor-view` |
| Fail closed | WATCH, never ALERT | STUB, never a wrong tile |

The template engine began here as `imon/render.py` and was lifted out
unchanged into `snow_core.templates`. `imon/config.py` and `imon/catalog.py`
are the parts specific to this project.
