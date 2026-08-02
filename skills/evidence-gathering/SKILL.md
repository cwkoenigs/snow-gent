---
name: evidence-gathering
description: >
  Query patterns for investigating a signal — establishing a baseline, finding
  correlated failures, and identifying blast radius.
when_to_use: >
  The brief is not enough to decide and you need to run queries before choosing
  a severity.
---

# Evidence gathering

Each `query_logs` call costs a round trip. Ask questions whose answer will
actually change your decision — if you would ALERT either way, do not run the
query.

## Is this new, or has it been happening?

The single highest-value query. `fingerprint_history` answers it for the exact
signature; this catches near-misses that fingerprint differently.

```sql
SELECT DATE_TRUNC('hour', TIMESTAMP) AS HR, COUNT(*) AS N
FROM <event_table>
WHERE TIMESTAMP > DATEADD('day', -7, SYSDATE())
  AND VALUE::STRING ILIKE '%<distinctive fragment>%'
GROUP BY 1 ORDER BY 1 DESC
LIMIT 50
```

Pick a fragment that is distinctive but not instance-specific: an error code or
a function name, never a UUID or a timestamp.

## Is it isolated or widespread?

```sql
SELECT
    RESOURCE_ATTRIBUTES:"snow.database.name"::STRING AS DB,
    RESOURCE_ATTRIBUTES:"snow.executable.name"::STRING AS OBJ,
    COUNT(*) AS N
FROM <event_table>
WHERE TIMESTAMP > DATEADD('hour', -2, SYSDATE())
  AND RECORD_TYPE = 'LOG'
  AND UPPER(RECORD:severity_text::STRING) IN ('ERROR', 'FATAL')
GROUP BY 1, 2 ORDER BY N DESC LIMIT 20
```

One object failing is a bug. Every object in a database failing is an outage.

## Did something change just before this started?

Deploys are the most common cause of a sudden new error class.

```sql
SELECT QUERY_TEXT, USER_NAME, ROLE_NAME, END_TIME
FROM TABLE(INFORMATION_SCHEMA.QUERY_HISTORY(
    END_TIME_RANGE_START => DATEADD('hour', -3, CURRENT_TIMESTAMP()),
    RESULT_LIMIT => 200))
WHERE QUERY_TYPE IN ('CREATE', 'ALTER', 'DROP', 'GRANT', 'REVOKE')
ORDER BY END_TIME DESC
```

A `DROP` or `REVOKE` shortly before the first occurrence is close to a
confirmed root cause — say so explicitly in the alert, with the user and time.

## Who is affected?

```sql
SELECT USER_NAME, ROLE_NAME, WAREHOUSE_NAME, COUNT(*) AS FAILURES
FROM TABLE(INFORMATION_SCHEMA.QUERY_HISTORY(
    END_TIME_RANGE_START => DATEADD('hour', -1, CURRENT_TIMESTAMP()),
    RESULT_LIMIT => 500))
WHERE ERROR_CODE IS NOT NULL
GROUP BY 1, 2, 3 ORDER BY FAILURES DESC
```

Failures concentrated in one service account is a scoped problem. Failures
spread across many users is a platform problem, and a tier more urgent.

## Discipline

- Two or three well-chosen queries beat eight scattershot ones. You have a
  bounded iteration budget and each query consumes one.
- Always bound by time. An unbounded scan of an event table is slow and returns
  more than the context window can hold.
- Read the result before running the next query. Chaining queries without
  reading the output is how the budget gets exhausted without a decision.
- If two queries have not clarified it, that itself is information: the signal
  is ambiguous, which argues for WATCH rather than a confident ALERT.
