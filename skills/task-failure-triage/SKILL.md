---
name: task-failure-triage
description: >
  How to assess a failed Snowflake task, including retry behaviour, dependency
  chains, and distinguishing a stuck pipeline from a single bad run.
when_to_use: >
  The signal source is task_history, or an error mentions a task, stream, or
  scheduled pipeline.
---

# Task failure triage

A failing task is rarely the thing the on-call cares about. The blocked
downstream chain is.

## Establish these four things before deciding

1. **Is this a retry?** `ATTEMPT_NUMBER > 1` in the sample record means
   Snowflake is already retrying. A first attempt failing is often noise; a
   final attempt failing is not.

2. **Is it a root task or a child?** A root task failure stops the entire DAG.
   A leaf task failure stops only itself. Query the dependency graph:

   ```sql
   SELECT NAME, PREDECESSORS, STATE, SCHEDULED_TIME
   FROM TABLE(INFORMATION_SCHEMA.TASK_DEPENDENTS(
       TASK_NAME => 'MY_DB.MY_SCHEMA.MY_TASK', RECURSIVE => TRUE))
   ```

3. **How long has it been failing?** One failure in a task that runs every five
   minutes is noise. Four consecutive failures means the pipeline is down and
   data is going stale.

   ```sql
   SELECT NAME, STATE, SCHEDULED_TIME, ERROR_MESSAGE
   FROM TABLE(INFORMATION_SCHEMA.TASK_HISTORY(
       SCHEDULED_TIME_RANGE_START => DATEADD('hour', -24, CURRENT_TIMESTAMP()),
       TASK_NAME => 'MY_TASK', RESULT_LIMIT => 50))
   ORDER BY SCHEDULED_TIME DESC
   ```

4. **Is the task even still scheduled?** A `SUSPENDED` task that stopped failing
   is not fixed — it stopped running. Silence after a burst of failures is a
   worse signal than the failures were.

## Severity guidance

- **CRITICAL** — a root task in a DAG with dependents has failed its final
  retry, or a task has failed every run for over an hour.
- **HIGH** — repeated failures (3+) of any task, or any failure of a task that
  feeds a downstream consumer.
- **MEDIUM** — a single failure on a first attempt where retries remain.
- **LOW / WATCH** — a task that fails intermittently and self-recovers, and
  whose fingerprint history shows this is its normal behaviour.

## Writing the alert

Name the task, the number of consecutive failures, the downstream tasks that are
now blocked, and the error. "Task LOAD_ORDERS has failed 4 consecutive runs since
02:15; 3 dependent tasks are blocked" is actionable. "A task failed" is not.

A task that is suspended rather than failing deserves its own explicit mention —
it is the failure mode people miss.
