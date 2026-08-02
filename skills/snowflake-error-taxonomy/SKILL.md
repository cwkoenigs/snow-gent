---
name: snowflake-error-taxonomy
description: >
  How to read Snowflake error codes and messages, and which classes of failure
  are transient, systemic, or human-caused.
when_to_use: >
  You have a query_history or task_history failure and need to know whether the
  error class is self-healing before deciding severity.
---

# Snowflake error taxonomy

Snowflake error codes are stable and carry more information than the message
text. Classify by code first, then read the message for specifics.

## Self-healing — rarely worth a page on their own

| Signal | Code(s) | Why it usually resolves |
|---|---|---|
| Warehouse suspended / resuming | 000605, 000630 | Auto-resume retries the statement |
| Transient network / internal | 000603, 300005 | Retried by the client or driver |
| Lock timeout on a table | 000625 | Concurrent DML; usually clears |
| Result set expired | 000707 | Client re-runs the query |

Escalate these only when the **rate** is abnormal. A dozen lock timeouts in a
15-minute window is a contention problem even though each one individually is
benign. Check with `query_logs` before dismissing.

## Systemic — escalate on first occurrence

| Signal | Code(s) | Why it matters |
|---|---|---|
| Insufficient privileges | 003001, 003011 | A grant was revoked or a role changed; blocks everything downstream |
| Object does not exist | 002003 | A drop, a failed deploy, or a wrong environment |
| Authentication failure | 390100, 390144 | Expired key-pair, disabled user, network policy |
| Storage integration / stage failure | 091003, 091016 | Cloud credentials expired; ingestion stops silently |

These do not fix themselves and usually block an entire pipeline. `object does
not exist` immediately after a deploy is the single most common real incident on
a Snowflake platform.

## Data / logic — depends on blast radius

| Signal | Code(s) | Judgement |
|---|---|---|
| Numeric value not recognised | 100038 | Bad upstream data. Escalate if it blocks a load, not if one row was rejected |
| String too long for column | 100078 | Schema drift upstream — worth flagging even at low volume |
| Division by zero | 100051 | Usually a logic bug in a transform |
| Statement timeout | 000630 | First occurrence = volume spike; repeated = regression. Check history |

## Reading the message

The useful part is usually after the last colon. Everything before it is
boilerplate. When the message references a file and row (`file 'x.csv', line 42,
column 3`), the failure is data-shaped and the fix is upstream — say so in the
alert rather than making the on-call go find it.

## What to do with this

- Look up the code before assigning severity. The message can mislead; the code
  cannot.
- If the code is in the self-healing table, use `query_logs` to check the rate
  across a longer window before choosing WATCH over ALERT.
- If the code is in the systemic table, ALERT even on a single occurrence, and
  name the role, object, and integration in the alert. That detail is what turns
  a five-minute investigation into a thirty-second one.
