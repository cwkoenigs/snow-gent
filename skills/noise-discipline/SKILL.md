---
name: noise-discipline
description: >
  How to tell a real incident from recurring background noise, and when to
  suppress rather than page.
when_to_use: >
  A signature has been seen many times before, the volume looks unusual, or you
  are weighing ALERT against WATCH.
---

# Noise discipline

Alert fatigue is the failure mode that kills monitoring systems. A channel that
pages ten times a night gets muted, and then the one real incident is missed.
Every unnecessary page makes the next real one less likely to be seen.

## The core question

Not "is this an error?" — everything you see is an error. The question is: **if
I page someone right now, will they be able to do something about it, and will
they agree it was worth being woken up?**

If the answer to either half is no, the decision is WATCH or SUPPRESS.

## Signals that argue for noise

- `fingerprint_history` shows hundreds of prior occurrences and few or no alerts.
- The occurrence count is steady across windows — background rate, not an event.
- The error class is self-healing (see `snowflake-error-taxonomy`).
- Prior episodes for this fingerprint were reviewed and marked NOISE.
- It fires at the same time every day — almost always a scheduled job's normal
  behaviour rather than an incident.

## Signals that argue for a real incident

- **Novel.** Never seen before. This is the strongest single signal you have.
- **Rate change.** A signature that normally appears twice an hour appearing
  forty times is an incident even if each occurrence is individually benign.
- **Spread.** The same error appearing across multiple services, warehouses, or
  databases at once suggests a shared cause.
- **Silence where there should be noise.** A pipeline that stopped logging
  entirely is worse than one logging errors.
- **A systemic error class** — permissions, missing objects, expired credentials.

## Rate change beats absolute volume

Check the baseline before judging volume. Use `query_logs`:

```sql
SELECT DATE_TRUNC('hour', TIMESTAMP) AS HR, COUNT(*) AS N
FROM <event_table>
WHERE TIMESTAMP > DATEADD('day', -7, SYSDATE())
  AND VALUE::STRING ILIKE '%<distinctive fragment>%'
GROUP BY 1 ORDER BY 1 DESC
```

Forty occurrences is meaningless on its own. Forty against a baseline of two is
an incident; forty against a baseline of fifty is Tuesday.

## When to SUPPRESS rather than WATCH

SUPPRESS is stronger than WATCH: it stops the signature reaching triage at all
until the window expires. Use it when you are confident the signature is benign
*and* expect it to keep firing — a known-broken dev job, a deprecated pipeline
nobody has removed, a third-party integration that logs errors on every poll.

Set `suppress_hours` to how long you expect the noise to last, not to forever.
A deploy-related burst deserves two hours; a known-broken dev job deserves a
week. Indefinite suppression (`null`) should be rare, because a suppressed
signature that later becomes a real incident is invisible.

## When uncertain

WATCH. It is recorded, it appears in `recent_episodes` for future runs, it
builds history for the fingerprint, and it wakes nobody. Uncertainty is not a
reason to page — it is a reason to gather one more window of evidence.
