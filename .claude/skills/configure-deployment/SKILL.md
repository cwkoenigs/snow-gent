---
name: configure-deployment
description: >
  Gather every value snow-gent needs and write deployment.yml, then render and
  verify. Discovers what already exists in the Snowflake account rather than
  guessing, and only asks the human what cannot be discovered.
when_to_use: >
  Standing up snow-gent in a new account, adding a second environment
  (dev/staging/prod), or regenerating deployment.yml after a rename.
---

# Configuring a snow-gent deployment

`deployment.yml` is the single source of truth: every Snowflake identifier the
project touches is declared there once and rendered into the SQL, the SPCS
service spec, and the agent's environment. This skill produces that file.

**Discover first, ask second.** Most of these values already exist in the
account. Asking a human to type an account identifier they will get subtly
wrong — when `SELECT` returns it exactly — wastes their time and introduces the
error you were trying to avoid.

## Procedure

### 1. Check what you are working with

```bash
ls deployment.yml 2>/dev/null && echo "EXISTS — updating, not creating"
snow connection list
```

If `deployment.yml` exists, read it first and treat this as an edit. Never
silently overwrite a working deployment; confirm which values are changing.

If there is no `snow` connection configured, stop and say so — every discovery
query below needs one, and guessing values defeats the purpose of the skill.

### 2. Discover from the account

Run these and use the results. Each maps to a specific field.

```sql
-- snowflake.account  (exact format needed for the image registry URL)
SELECT CURRENT_ORGANIZATION_NAME() || '-' || CURRENT_ACCOUNT_NAME() AS ACCOUNT;

-- snowflake.admin_role / grant_agent_role_to — what can this user actually use?
SHOW GRANTS TO USER CURRENT_USER();

-- telemetry.event_table_* — is one already configured account-wide?
SHOW PARAMETERS LIKE 'EVENT_TABLE' IN ACCOUNT;

-- ...and do any exist to point at?
SHOW EVENT TABLES IN ACCOUNT;

-- cortex.model — verify availability in THIS region before writing it down.
-- Try in order and take the first that returns without error.
SELECT SNOWFLAKE.CORTEX.COMPLETE('claude-4-sonnet', 'Reply with the single word OK.');

-- cortex.embed_model — confirm the dimension is 768 (the LESSONS column type).
SELECT VECTOR_DIMS(
    SNOWFLAKE.CORTEX.EMBED_TEXT_768('snowflake-arctic-embed-m-v1.5', 'probe'));

-- notification.recipients — only verified user emails can receive mail.
SHOW USERS;   -- read the "email" and "disabled" columns

-- compute.instance_family — what this account may provision.
SHOW COMPUTE POOLS;

-- Reuse rather than duplicate: do any of our objects already exist?
SHOW WAREHOUSES LIKE '%GENT%';
SHOW DATABASES LIKE '%OBSERV%';
SHOW INTEGRATIONS;
```

Report what you found before writing anything. If an event table already exists
and is set at the account level, that is a strong signal to point at it and set
`set_account_event_table: false` — re-pointing an account's telemetry is
disruptive and rarely what someone wants as a side effect of installing a
monitoring agent.

### 3. Ask only what is left

Genuinely undiscoverable, and worth one batched question each:

| Field | Why you must ask |
|---|---|
| `notification.recipients` | Which humans should be paged. Cross-check against `SHOW USERS`; warn about any address that is not a verified user email, because `SYSTEM$SEND_EMAIL` will silently drop it. |
| `agent.database` / `schema` | Naming convention is a house decision. Offer the default `OBSERVABILITY.SNOW_GENT`. |
| `behavior.min_severity_to_alert` | Tolerance for noise. Default `HIGH`. |
| `behavior.poll_interval_seconds` | How fast they need to know. Default 300s. |
| Environment name | Only if standing up more than one — it drives the suffixes in step 4. |

Do **not** ask about `max_iterations`, `dedupe_window_minutes`,
`max_groups_per_run`, or `instance_family`. The defaults are sound and asking
turns a two-minute setup into an interrogation. Mention that they exist.

### 4. Write deployment.yml

Start from `assets/deployment.template.yml` in this skill directory. Fill in
what you discovered, keep the comments, and delete nothing.

`behavior.dry_run` **stays `true`.** The first deployment must not send mail
before a human has reviewed a day of decisions. Say this explicitly rather than
quietly setting it — someone who wanted live alerting immediately needs to know
it is off and why.

For a second environment, suffix every account-level identifier so the two
cannot collide:

```yaml
agent:
  role: SNOW_GENT_ROLE_DEV
  database: OBSERVABILITY_DEV
  warehouse: SNOW_GENT_WH_DEV
notification:
  integration: SNOW_GENT_EMAIL_INT_DEV
compute:
  pool: SNOW_GENT_POOL_DEV
service:
  name: SNOW_GENT_SVC_DEV
```

`agent.schema` may stay the same — it is qualified by the database.

### 5. Render and verify

```bash
make render
```

Then actually read the output. The renderer catches unknown variables, but it
cannot catch a plausible-but-wrong value:

```bash
grep -rn '<%' build/ && echo "BUG: unrendered tokens"   # must find nothing
cat build/agent.env
grep -n 'ALLOWED_RECIPIENTS' build/sql/03_notification_integration.sql
grep -n 'image:' build/sql/06_service.sql
```

Check specifically that:

- The registry URL is fully lowercase. Snowflake lowercases identifiers in
  registry paths, and a mixed-case image path is the most common reason an SPCS
  service fails to start.
- `SNOW_GENT_EVENT_TABLE` in `build/agent.env` matches the table you found in
  step 2, not the template default.
- `cortex.embed_model` matches between `build/agent.env` and
  `build/sql/02_memory_tables.sql`. A mismatch is silent and poisonous: lessons
  get embedded with one model and queried with another, so retrieval returns
  plausible-looking nonsense forever.

### 6. Apply and confirm

```bash
make sql        # renders, then applies build/sql/0*.sql in order
make doctor     # connection, grants, Cortex, embeddings, sources, integration
```

`doctor` must be all-PASS before building an image. If the notification check
passes, still send the test email — `doctor` confirms the integration is
visible but deliberately does not exercise delivery:

```sql
CALL SYSTEM$SEND_EMAIL('<integration>', '<recipient>', 'snow-gent test', 'Path works.');
```

## After a change

`deployment.yml` is not write-once. When something is renamed or retuned:

```bash
make render
snow sql -f build/sql/06_service.sql   # or ALTER SERVICE ... FROM SPECIFICATION
```

Changing `agent.database` or `agent.schema` after go-live **moves the agent's
memory**. `LESSONS`, `EPISODES`, and `FEEDBACK` do not follow a rename — clone
them across first, or the agent silently starts over with no history and the
regression looks like a model problem.

## What not to do

- Do not hardcode an identifier into a template. If it belongs to the
  deployment, it belongs in `deployment.yml`; add a variable, and add it to
  `DERIVATION_INPUTS` in `render.py` if it only feeds a derived value.
- Do not edit `build/`. It is regenerated and gitignored.
- Do not put credentials in `deployment.yml`. It is committed. Credentials go
  in `.env` (gitignored), and in SPCS there are none — the container uses the
  mounted OAuth token.
