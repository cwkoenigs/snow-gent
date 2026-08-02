---
name: alert-writing
description: >
  How to write the title, summary, and recommended actions of an alert so the
  person receiving it can act without opening a laptop first.
when_to_use: >
  You have decided to ALERT and are composing the decision fields.
---

# Writing an alert someone can act on

The reader is on their phone, half asleep, and has not seen any of your
reasoning. Assume no context.

## Title

One line. Name the thing that is broken and what it affects. No severity prefix
(the harness adds it), no "Alert:", no "Error detected in".

- Bad: `Error in pipeline`
- Bad: `ALERT: Multiple failures detected in the system`
- Good: `LOAD_ORDERS task failing since 02:15 — 3 downstream tasks blocked`
- Good: `Grant revoked on RAW.EVENTS — all ingestion queries failing with 003001`

## Summary

Two to four sentences, in this order:

1. What is broken.
2. What it affects — the downstream consequence, not the log line.
3. When it started and whether it is ongoing or resolved.

Do not restate the error message; it appears verbatim further down the email.
Do not describe your investigation. The reader wants the conclusion.

## Likely cause

Commit to your best explanation and say how confident you are in it. A wrong-but-
stated hypothesis is more useful than a hedge, because the reader can disprove it
in seconds. If you genuinely cannot tell, write `unknown` — do not pad it with
speculation dressed as analysis.

## Recommended actions

Two to four concrete first steps, most useful first. Each should be something
the reader can actually do:

- Good: `Check whether the 01:50 deploy dropped RAW.EVENTS: SELECT * FROM
  RAW.INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME = 'EVENTS'`
- Good: `Resume the suspended task: ALTER TASK MY_DB.MY_SCHEMA.LOAD_ORDERS RESUME`
- Bad: `Investigate the root cause`
- Bad: `Monitor the situation`

Include the actual SQL or command where you know it. Saving the reader from
composing a query at 3am is most of the value you add.

## What not to do

- Do not speculate about business impact you cannot verify. "This may affect
  revenue reporting" is noise unless you checked what reads the table.
- Do not include your reasoning trace. It is recorded in the episode; the email
  is for acting, not for auditing.
- Do not stack caveats. If you are uncertain enough to hedge every sentence, the
  right decision was WATCH, not ALERT.
