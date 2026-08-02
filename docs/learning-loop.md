# The learning loop

The claim "the agent learns" is easy to make and usually means "we append to a
log file." This document describes what actually changes behaviour here, and
why each piece is built the way it is.

## What "learning" means concretely

After a month of use, the agent should:

- Stop paging about things a human marked as noise.
- Escalate faster on error classes that turned out to matter.
- Apply a lesson learned about *one* wording of a problem to a *differently
  worded* instance of the same problem.
- Have quietly discarded its own bad generalisations.

All four are observable in `AGENT_SCORECARD` and `LESSONS_SCORED`.

## The four mechanisms

### 1. Fingerprint statistics — free, exact

Every signature accumulates first/last seen, total count, times alerted, times
suppressed. It answers "have we seen this before?" with certainty and costs no
tokens.

This is deliberately not the model's job. "Is this novel?" is the single
highest-value input to a triage decision, and it should never depend on
inference being available or correct.

### 2. Suppressions — a hard mute, checked first

An active suppression short-circuits *before* the model is called. That ordering
is what makes suppression trustworthy: a suppressed signature cannot be
re-escalated by a model having an off day, and the tokens are never spent.

Suppressions are written three ways, with deliberately different authority:

| Written by | Constraints |
|---|---|
| The agent, on a `SUPPRESS` decision | Only below the alert severity floor, only above `min_confidence_to_suppress`, only if the signature has never paged. Always time-boxed to at most `max_suppress_hours`. |
| A human, on a `NOISE` verdict for an alerted episode | A week-long mute, applied automatically by the reflection pass. |
| A human, directly in SQL | Unconstrained, including indefinite. |

Only a human can mute something that has already paged, or mute it forever. The
agent gets the cheap, reversible version of the power.

### 3. Lessons — semantic, retrieved, scored

A lesson is a `(pattern, guidance, rationale)` triple with an embedding and a
win/loss record.

**Retrieval** embeds the incoming error and takes the top-k most similar active
lessons above the confidence floor. Similarity rather than keyword matching is
the point: a lesson about `Object 'RAW.EVENTS' does not exist` should fire on
`Object 'STAGING.ORDERS' does not exist` too.

**Injection** puts the retrieved lessons in the brief along with their track
record, so the model can weigh a lesson with four wins differently from one with
two losses. The system prompt tells it explicitly that lessons are prior
experience rather than orders, and to say so when it sets one aside.

**Scoring** happens in `LESSONS_SCORED`:

```
effective_confidence = (seed + wins + 1) / (1 + wins + losses + 2)
```

Laplace smoothing, so a lesson with no verdicts keeps its seeded confidence and
evidence progressively overrides it. Retrieval filters on this column, not on
the raw seed — which means demotion is automatic and requires no cleanup job.

### 4. Reflection — three phases, two of them deterministic

Run daily (via a Snowflake task) or every N cycles.

**Phase 1: credit assignment.** Deterministic. Every unprocessed verdict is
applied to the lessons its episode cited:

| Verdict | Action taken | Outcome |
|---|---|---|
| `USEFUL` | `ALERTED` | win |
| `NOISE` | `ALERTED` | loss (+ auto-suppress for a week) |
| `NOISE` | `SUPPRESSED`/`WATCHED` | win — it correctly stayed quiet |
| `MISSED` | `SUPPRESSED`/`WATCHED` | loss — it should have paged |
| `WRONG_SEVERITY` | any | loss — directionally right, miscalibrated |

**Phase 2: distillation.** Inferential. The model reads recent episodes *with
their verdicts* and proposes generalisable lessons. Reviewed episodes are sorted
first, because human-labelled data is worth far more than unlabelled volume.

Two constraints keep this from degrading:

- *Deduplication.* New lessons are embedded and rejected at ≥0.93 similarity to
  an existing one; a near-duplicate instead nudges the original's confidence up,
  on the theory that independently re-deriving a lesson is evidence it was right.
  Without this, every pass would restate the same insight in new words until
  retrieval returned nothing but paraphrases of one idea.
- *An explicit bar for generality.* The prompt says, with examples, that a lesson
  restating one incident is worthless, and that proposing nothing is a perfectly
  good outcome. Models will otherwise manufacture patterns from a thin sample.

**Phase 3: retirement.** Deterministic. Lessons with at least four verdicts and
an effective confidence below the floor are deactivated. The evidence threshold
matters — without it a single unlucky verdict would retire a good lesson.

## Why phases 1 and 3 are not the model's job

If the model both generated lessons and scored them, there would be no ground
truth anywhere in the loop. It would reinforce its own output and drift, and the
drift would look like learning right up until it stopped working.

Human verdicts are the only ground truth in the system. Everything that consumes
them — credit assignment, promotion, retirement — is arithmetic on purpose.

## Getting feedback out of humans

The loop is only as good as its verdict volume, and a review workflow that takes
more than one line does not get used. So the entire human interface is one
statement, and its exact text is printed at the bottom of every alert email:

```sql
CALL OBSERVABILITY.SNOW_GENT.SUBMIT_FEEDBACK('E-abc123', 'NOISE', 'nightly reload');
```

Also available as `snow-gent feedback E-abc123 NOISE --note "nightly reload"`.

The `note` is the highest-value field. `NOISE` alone teaches "not this
fingerprint." `NOISE, "this is the nightly reload window, expected until 03:00"`
gives the distillation pass something it can generalise into a lesson that
covers next month's reload too.

## Inspecting what it has learned

```sql
-- Current beliefs, strongest first.
SELECT KIND, PATTERN, LESSON, EFFECTIVE_CONFIDENCE, WIN_COUNT, LOSS_COUNT, HIT_COUNT
FROM OBSERVABILITY.SNOW_GENT.LESSONS_SCORED
WHERE ACTIVE = TRUE
ORDER BY EFFECTIVE_CONFIDENCE DESC;

-- Lessons that are retrieved often but never validated: your review backlog.
SELECT LESSON_ID, PATTERN, HIT_COUNT
FROM OBSERVABILITY.SNOW_GENT.LESSONS_SCORED
WHERE HIT_COUNT > 10 AND WIN_COUNT + LOSS_COUNT = 0;

-- Is it actually getting better?
SELECT * FROM OBSERVABILITY.SNOW_GENT.AGENT_SCORECARD ORDER BY DAY DESC LIMIT 30;

-- Episodes awaiting a verdict.
SELECT EPISODE_ID, CREATED_AT, SEVERITY, ACTION, TITLE
FROM OBSERVABILITY.SNOW_GENT.EPISODE_REVIEW
WHERE VERDICT IS NULL AND ACTION = 'ALERTED'
ORDER BY CREATED_AT DESC;
```

## Correcting it

Lessons are rows. Edit them.

```sql
-- Retire one immediately.
UPDATE OBSERVABILITY.SNOW_GENT.LESSONS SET ACTIVE = FALSE WHERE LESSON_ID = 'L-abc';

-- Teach it something directly, without waiting for reflection.
INSERT INTO OBSERVABILITY.SNOW_GENT.LESSONS
    (LESSON_ID, KIND, PATTERN, LESSON, RATIONALE, SOURCE, CONFIDENCE, EMBEDDING)
SELECT 'L-manual-1', 'ESCALATE',
       'Any failure referencing the FINANCE_CLOSE schema during month-end',
       'Escalate to CRITICAL. This blocks the close and has a hard deadline.',
       'Business-critical window; the usual retry tolerance does not apply.',
       'human', 0.9,
       SNOWFLAKE.CORTEX.EMBED_TEXT_768('snowflake-arctic-embed-m-v1.5',
           'Any failure referencing the FINANCE_CLOSE schema during month-end :: '
        || 'Escalate to CRITICAL. This blocks the close and has a hard deadline.');
```

A hand-written lesson with a high seed confidence is the fastest way to encode
something you already know, rather than waiting for the agent to learn it the
expensive way.
