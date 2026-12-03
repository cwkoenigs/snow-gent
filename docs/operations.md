# Operations

## First week

**Day 0 — deploy in dry run.** `behavior.dry_run: true` is the shipped default in
`deployment.yml`.
Decisions are recorded, no email is sent.

```bash
make doctor
make logs
```

**Days 1–3 — read what it would have done.**

```sql
SELECT CREATED_AT, SEVERITY, ACTION, CONFIDENCE, TITLE, SUMMARY
FROM OBSERVABILITY.SNOW_GENT.EPISODES
WHERE CREATED_AT > DATEADD('day', -1, SYSDATE())
ORDER BY IFF(ACTION = 'ALERTED', 0, 1), CREATED_AT DESC;
```

Give a verdict on every `ALERTED` episode, and on any `WATCHED` one that should
have paged (`MISSED`). This is the training data — a day of verdicts is worth
more than a month of unlabelled runs.

**Day 3 — reflect, then read what it concluded.**

```bash
make reflect
```

```sql
SELECT KIND, PATTERN, LESSON, CONFIDENCE FROM OBSERVABILITY.SNOW_GENT.LESSONS
WHERE SOURCE = 'reflection' ORDER BY CREATED_AT DESC;
```

Delete anything that is a restatement of a single incident rather than a
generalisation. Early passes need this pruning; it settles down once there are
enough verdicts.

**Day 5 — go live.** Set `behavior.dry_run: false` in `deployment.yml`, then:

```bash
make render
snow sql -q "ALTER SERVICE <fqn>.<service> FROM SPECIFICATION \$\$ ... \$\$;"
```

Use the spec body from `build/sql/06_service.sql`. Schedule reflection as a task
(commented at the bottom of `sql/06_service.sql.tmpl`).

## Tuning

**Too many alerts.** In order of preference:

1. Give more `NOISE` verdicts. This is the mechanism working as designed.
2. Raise `behavior.min_severity_to_alert` to `CRITICAL` in `deployment.yml`.
3. Widen `behavior.dedupe_window_minutes`.

   Both need `make render` plus an `ALTER SERVICE ... FROM SPECIFICATION` to
   take effect on a running service.
4. Add explicit suppressions for known-broken things nobody intends to fix:

   ```sql
   INSERT INTO OBSERVABILITY.SNOW_GENT.SUPPRESSIONS (FINGERPRINT, REASON)
   VALUES ('abc123def456', 'legacy dev job, decommission scheduled Q4');
   ```

**Too few alerts.** Check in this order:

1. Is anything being collected at all? `SELECT * FROM AGENT_RUNS ORDER BY STARTED_AT DESC LIMIT 10`
   — if `GROUPS_CONSIDERED` is 0, the problem is upstream of the agent.
2. Is `MONITOR ON ACCOUNT` granted? Without it, `QUERY_HISTORY` shows only the
   agent's own queries — and those are deliberately left out, so the collector
   returns nothing at all.
3. Is `LOG_LEVEL` set such that anything reaches the event table?
4. Are decisions landing below the severity floor? Compare proposed severity in
   `EPISODES` against `behavior.min_severity_to_alert`.
5. Give `MISSED` verdicts on things it stayed quiet about. That is the direct
   corrective.

**Alerts are vague.** The `alert-writing` skill governs this. Edit
`skills/alert-writing/SKILL.md` and rebuild — no code change, no redeploy of
anything but the image.

## Debugging a specific decision

Every decision is fully reconstructable.

```sql
-- 1. Find the episode.
SELECT EPISODE_ID, RUN_ID, FINGERPRINT, SEVERITY, ACTION, TITLE, CONFIDENCE, LESSONS_USED
FROM OBSERVABILITY.SNOW_GENT.EPISODES WHERE EPISODE_ID = 'E-abc123';

-- 2. Replay the reasoning: brief, every tool call, every result, the decision.
SELECT STEP, KIND, TOOL_NAME, PAYLOAD, LATENCY_MS
FROM OBSERVABILITY.SNOW_GENT.AGENT_TRACE
WHERE RUN_ID = 'R-xyz789' ORDER BY STEP;

-- 3. See which lessons were in play.
SELECT LESSON_ID, KIND, PATTERN, LESSON, EFFECTIVE_CONFIDENCE
FROM OBSERVABILITY.SNOW_GENT.LESSONS_SCORED
WHERE LESSON_ID IN (SELECT VALUE::STRING FROM OBSERVABILITY.SNOW_GENT.EPISODES,
                    LATERAL FLATTEN(LESSONS_USED) WHERE EPISODE_ID = 'E-abc123');
```

If the reasoning looks sound but the outcome was wrong, the lesson set is the
problem. If the reasoning is unsound, the prompt or a skill is the problem.

## Common failures

| Symptom | Likely cause |
|---|---|
| `doctor` fails on cortex complete | Model not available in your region. Try another and set `cortex.model` in `deployment.yml`. |
| `doctor` fails on the event table | Table does not exist, or `SELECT` not granted to `SNOW_GENT_ROLE`. |
| Query history returns ~0 rows | `MONITOR ON ACCOUNT` not granted. |
| Email never arrives | Recipient not in `ALLOWED_RECIPIENTS`, or not a verified Snowflake user email. Run the test `CALL` in `build/sql/03_notification_integration.sql`. |
| Service will not start | Wrong image architecture (SPCS requires `linux/amd64`; `make build` sets it), or a mixed-case image path. `make render` lowercases it for you. |
| Every episode is `degraded: true` | The model is not returning parseable JSON. Check `AGENT_TRACE` for `ERROR` rows. |
| Cycle overruns the interval | Too many groups. Lower `behavior.max_groups_per_run` or raise the interval; the log warns when this happens. The next cycle widens its window to cover what the slow one left unread. |
| Run is `OK` but `ERROR` is set | One or more groups failed and were skipped; the rest of the cycle completed. The text names the fingerprints. |
| `render error` about the lookback | `behavior.lookback_minutes` is shorter than `behavior.poll_interval_seconds`, which would leave unread gaps between cycles. Raise one or lower the other. |
| Log says a setting was replaced at startup | The agent was started with a value `make render` would refuse (a short lookback, a zero budget, a bad advisor setting). It corrected it and carried on, because a monitor that will not start is worse. Fix the value in `deployment.yml` and re-render. |
| A long-quiet signature reappears after a restart | Expected. After downtime the first cycle reads back to the last successful one, up to six hours. |

## Routine queries

```sql
-- Health.
SELECT RUN_ID, STARTED_AT, STATUS, GROUPS_CONSIDERED, ALERTS_SENT, ITERATIONS, ERROR
FROM OBSERVABILITY.SNOW_GENT.AGENT_RUNS ORDER BY STARTED_AT DESC LIMIT 20;

-- Noisiest signatures — suppression candidates.
SELECT FINGERPRINT, LEFT(SAMPLE_MESSAGE, 100) AS MSG, TOTAL_SEEN, TIMES_ALERTED
FROM OBSERVABILITY.SNOW_GENT.FINGERPRINT_STATS
ORDER BY TOTAL_SEEN DESC LIMIT 20;

-- Delivery failures (decided to alert, mail did not go out).
SELECT ALERT_ID, SENT_AT, SUBJECT, ERROR FROM OBSERVABILITY.SNOW_GENT.ALERTS
WHERE STATUS = 'FAILED' ORDER BY SENT_AT DESC;

-- Cortex spend attributable to the agent.
SELECT DATE_TRUNC('day', START_TIME) AS DAY, SUM(TOKENS) AS TOKENS, SUM(TOKEN_CREDITS) AS CREDITS
FROM SNOWFLAKE.ACCOUNT_USAGE.CORTEX_FUNCTIONS_USAGE_HISTORY
WHERE START_TIME > DATEADD('day', -30, SYSDATE())
GROUP BY 1 ORDER BY 1 DESC;
```

## Service control

```bash
make status
make logs
snow sql -q "ALTER SERVICE OBSERVABILITY.SNOW_GENT.SNOW_GENT_SVC SUSPEND;"
snow sql -q "ALTER SERVICE OBSERVABILITY.SNOW_GENT.SNOW_GENT_SVC RESUME;"
```

Suspending the service stops monitoring but preserves all memory — the agent
resumes with everything it had learned.

## Upgrading

```bash
make build && make push               # registry target comes from deployment.yml
make render
snow sql -f build/sql/06_service.sql  # or ALTER SERVICE ... FROM SPECIFICATION
```

Memory lives in tables, not in the image, so upgrades never lose learned state.
Before running `build/sql/99_teardown.sql`, clone `LESSONS`, `EPISODES`, and `FEEDBACK`
— they are the only things in this repo that cannot be rebuilt from code.
