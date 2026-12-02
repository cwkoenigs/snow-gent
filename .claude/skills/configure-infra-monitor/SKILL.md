---
name: configure-infra-monitor
description: >
  Fit infra_monitor/v2/monitor.yml to a real account, render and apply it, then
  read back what the monitor could see and which grants would let it see more.
  Discovers roles, grants, warehouses and schema names rather than guessing, and
  only asks the human what cannot be discovered.
when_to_use: >
  Installing infra_monitor v2 in an account, upgrading a v1 install, fitting the
  layer rules to an account's real schema names, or re-checking after a role's
  grants change.
---

# Configuring infra_monitor v2

`infra_monitor/v2/monitor.yml` is the single source of truth. The SQL, the
candidate SQL in `catalog/`, and the Snowsight dashboard are all rendered from
it. This skill fits that file to an account and confirms the result.

**Discover first, ask second.** The account knows its own warehouses, schemas
and grants. Asking a human to type a schema list they will get subtly wrong —
when `SHOW SCHEMAS` returns it exactly — wastes their time and adds the error
you were trying to avoid.

**The role is the monitor's eyes.** `SETUP()` builds every view from what the
*current role* can read, and the views are owned by that role. Settle which role
this runs as before anything else; every other answer depends on it.

## Procedure

### 1. Check what you are working with

```bash
snow connection list
git diff --stat infra_monitor/v2/monitor.yml   # shipped defaults, or already fitted?
```

No connection configured: stop and say so. Every discovery step below needs
one, and guessing the values defeats the purpose of the skill.

If `monitor.yml` has already been fitted to an account, treat this as an edit.
Never silently overwrite it; say which values change.

### 2. Discover from the account

Run as the role the monitor will run as (`-c <conn>`, and `USE ROLE` if needed).

```sql
-- Who and where. CURRENT_ROLE() is the role whose view of the account you get.
SELECT CURRENT_ACCOUNT(), CURRENT_ROLE(), CURRENT_WAREHOUSE();

-- Can this role read ACCOUNT_USAGE? Success means most views get their best source.
SELECT 1 FROM SNOWFLAKE.ACCOUNT_USAGE.TABLES LIMIT 1;

-- ACCESS_HISTORY needs Enterprise Edition or higher; V_OBJECT_USAGE depends on it.
SELECT 1 FROM SNOWFLAKE.ACCOUNT_USAGE.ACCESS_HISTORY LIMIT 1;

-- schedule.warehouse, if they want the daily rebuild.
SHOW WAREHOUSES;

-- Is there an install already? (v1 or v2 — see step 5.)
SHOW SCHEMAS IN DATABASE INFRA_MONITOR;
SHOW TABLES IN SCHEMA INFRA_MONITOR.CORE;
```

Then fit the layer rules to the real schema names, offline:

```bash
snow sql -c <conn> --format json -q "SHOW SCHEMAS IN ACCOUNT" \
  | (cd infra_monitor/v2 && uv run python -m imon classify)
```

`classify` applies the configured rules exactly as `V_OBJECT_INVENTORY` will
(first match by priority, full-match regex on `UPPER(DB.SCHEMA)`) and lists what
lands in `9-UNCLASSIFIED`.

Report what you found before writing anything.

### 3. Fit the layer rules

For the unclassified schemas, look for the account's *naming conventions* — a
prefix, a suffix, a database per team — and propose one rule per convention, not
one rule per schema. A rule that lists schema names breaks with the next schema
someone creates.

Re-run `classify` after each change and show the human the counts before and
after. Stop when what is left is genuinely unclassifiable; the dashboard's
schema catalog shows `9-UNCLASSIFIED` rows, so the remainder stays visible.

Layer names must look like `3-CURATED` (a digit, a dash, a name): the digit sets
the sort order in every chart. `0-SYSTEM` is hidden from the dashboard; the
monitor's own database is mapped to `6-OPS` automatically.

### 4. Ask only what is left

| Field | Why you must ask |
|---|---|
| Which role to monitor as | Decides what the monitor can see, and who owns its views. If it is not the current role, everything in step 2 needs re-running as that role. |
| `monitor.database` / `schema` | Naming is a house decision. Offer `INFRA_MONITOR.CORE` (v1's location, so v2 upgrades it in place). |
| `schedule.enabled` (+ `warehouse`) | A daily task spends credits and runs as its owner role. Offer the warehouses you found. |
| The layer rules from step 3 | Confirm the proposed conventions; they are a judgement about the account. |

Do **not** ask about `windows`, `freshness`, `security.dormant_days` or
`security.admin_roles`. The defaults are sound, and asking turns a two-minute
setup into an interrogation. Mention that they exist.

### 5. Upgrading a v1 install

If `SHOW TABLES` found `VIEW_CANDIDATES` or a `LAYER_RULES` with an `IS_CUSTOM`
column, this is v1. Before applying v2 over it:

```sql
SELECT * FROM INFRA_MONITOR.CORE.LAYER_RULES WHERE IS_CUSTOM;
SELECT VIEW_NAME, SOURCE FROM INFRA_MONITOR.CORE.VIEW_CANDIDATES WHERE IS_CUSTOM;
```

- Custom layer rules move into `monitor.yml`. v2 replaces `LAYER_RULES` wholesale
  on every apply, so a rule left only in the table is lost.
- Custom candidates move into `catalog/` (see the `add-monitor-view` skill).
  v2's `SETUP()` never reads candidate SQL from a table.
- v1 leaves objects v2 does not use: the `VIEW_CANDIDATES` table and the
  `V_TASK_RUNS_7D` and `V_OBJECT_USAGE_30D` views (renamed in v2 to
  `V_TASK_RUNS` and `V_OBJECT_USAGE`). List them for the human to drop. Do
  not drop them yourself: a dashboard or query outside this repo may read them.

### 6. Write, render, and read the result

Edit `monitor.yml` in place, keeping its comments. Then:

```bash
make monitor-verify
```

`verify` refuses to write `build/` if any check fails: an unrendered token, a
dashboard tile reading a view the catalog does not build, or config that nothing
reads. Then **read the summary**. The checks catch inconsistency; only reading
catches a value that is valid and wrong:

- The `monitor` line is the database and schema the human agreed to.
- A window marked `(clamped from …)` is a fallback that keeps less history than
  configured. That is expected for the INFORMATION_SCHEMA fallbacks. Say so if
  ACCOUNT_USAGE was unreadable in step 2, because the dashboard will cover
  days, not weeks.
- `schedule` says what the human chose.

### 7. Apply, then read what the monitor could see

```bash
make monitor-sql CONN=<conn>      # as the role from step 4
make monitor-status CONN=<conn>
```

For each row with `IS_DEGRADED = TRUE`, `TO_UPGRADE` names the grant that would
move the view to its best source, and `FALLBACK_REASONS` says why each better
source failed. Report both to the human. **Granting is their decision, not
yours.** `IMPORTED PRIVILEGES` on `SNOWFLAKE` exposes all of ACCOUNT_USAGE,
including every user's query text. If they want something narrower, look up
which `SNOWFLAKE` database roles cover the views listed in the hint. Read
Snowflake's documentation for that; do not guess. After a grant, re-run
`CALL <fqn>.SETUP();` and check `monitor-status` again.

### 8. The dashboard

Put `infra_monitor/v2/build/infra_monitor.dash` into the human's Snowsight
workspace with `PUT` to `snow://workspace/USER$.PUBLIC.DEFAULT$/versions/head/<folder>/`
(`AUTO_COMPRESS=FALSE`), exactly as the v2 README shows, then `GET` it back and
`cmp` it with the local file. Write to a new folder rather than over an existing
`.dash`: a `.dash-parts/` folder beside one holds Snowsight edits, and which
copy wins has not been established. Anyone reading it needs `SELECT` on the views. The views run
with their owner's rights, so a reader sees what the monitoring role sees. Grant
that deliberately: `V_USERS` and `V_ROLE_GRANTS` are security data.

**Do not keep edits made in Snowsight.** The next render overwrites the
dashboard. If an edit is worth keeping, as v1's scorecard fix was, port it into
`imon/dashboard.py`. A hand edit that lives only in the exported file is how
v1's generator and its dashboard drifted apart.

## What not to do

- Do not hardcode an identifier, window or threshold into a template, a catalog
  file or `dashboard.py`. If it belongs to the deployment, it belongs in
  `monitor.yml`. The unused-config check fails until something reads a new key.
- Do not edit `build/`. It is regenerated and gitignored.
- Do not run `SETUP()` as ACCOUNTADMIN just to get a clean `V_BUILD_STATUS`.
  The views would be owned by ACCOUNTADMIN, and the monitor would describe an
  account no working role can see.
- Do not put credentials in `monitor.yml`. It is committed.
