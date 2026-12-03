"""The reflection pass: turn accumulated experience into durable lessons.

Runs on a slower cadence than triage (daily is a good default). Three phases:

  1. Credit assignment — deterministic. Every unprocessed verdict is applied to
     the lessons the episode cited. USEFUL/NOISE agreement is a win; a wrong
     call is a loss. This is plain arithmetic and needs no model.

  2. Distillation — inferential. The model reads recent episodes together with
     their verdicts and proposes generalisable lessons. Only patterns *across*
     episodes are worth recording; a lesson that restates one incident is
     retrieval noise forever.

  3. Retirement — deterministic. Lessons whose effective confidence has decayed
     below the floor after enough evidence are deactivated.

Phases 1 and 3 being deterministic is the point. If the model were responsible
for scoring its own past advice, the loop would have no ground truth in it and
would drift on its own outputs.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from snow_core.db import Db
from snow_core.env import clamp

from .config import Config
from .cortex import Cortex
from .memory import Memory

log = logging.getLogger(__name__)

MIN_EVIDENCE_TO_RETIRE = 4

REFLECT_SYSTEM = """\
You are the learning component of snow-gent, an on-call triage agent for a \
Snowflake data platform.

You are shown recent triage decisions the agent made, and — where a human \
reviewed them — whether each decision was right. Your job is to extract lessons \
that will make future triage better.

A good lesson generalises. It describes a *class* of situation and what to do \
about it, in words that will still match when the same underlying problem \
surfaces with a different error string, table name, or timestamp.

A bad lesson restates one incident. "Task LOAD_ORDERS failed on Tuesday" teaches \
nothing; "task failures in the nightly reload window are retried automatically \
and only matter after the third consecutive failure" teaches something.

Only propose a lesson when the evidence supports it — ideally two or more \
episodes pointing the same way, or one unambiguous human correction. Proposing \
nothing is a perfectly good outcome and much better than manufacturing patterns \
out of a thin sample. Existing lessons are listed so you do not restate them; \
near-duplicates are rejected automatically.

Reply with a single JSON object and nothing else:

{"reasoning": "what you noticed across these episodes",
 "lessons": [
   {"kind": "SUPPRESS|ESCALATE|CONTEXT|RUNBOOK",
    "pattern": "the class of situation, phrased to match rewordings",
    "lesson": "what to do when it matches",
    "rationale": "why — future runs use this to judge whether it applies",
    "confidence": 0.1-0.8,
    "evidence_episode_ids": ["E-..."]}
 ]}

Return {"reasoning": "...", "lessons": []} when nothing generalisable emerged.
"""


class Reflector:
    def __init__(self, db: Db, cfg: Config) -> None:
        self.db = db
        self.cfg = cfg
        self.cortex = Cortex(db, cfg.cortex_model, cfg.embed_model)
        self.memory = Memory(db, cfg, self.cortex)

    def run(self, lookback_hours: int = 168) -> dict[str, Any]:
        log.info("reflection pass over the last %d hours", lookback_hours)
        credit = self._assign_credit()
        distilled = self._distil(lookback_hours)
        retired = self._retire()

        summary = {"credit_assignment": credit, "distillation": distilled, "retired": retired}
        log.info("reflection complete: %s", json.dumps(summary, default=str))
        return summary

    # -- phase 1: credit assignment ----------------------------------------

    def _assign_credit(self) -> dict[str, Any]:
        """Apply unprocessed human verdicts to the lessons each episode cited.

        The mapping is the honest one:
          - The agent ALERTED and a human said USEFUL      -> the lessons helped.
          - The agent ALERTED and a human said NOISE       -> they hurt.
          - The agent SUPPRESSED/WATCHED and a human said
            MISSED (it mattered)                            -> they hurt.
          - WRONG_SEVERITY                                  -> a partial loss;
            the call was directionally right but miscalibrated.
        """
        pending = self.db.query(
            f"""
            SELECT f.FEEDBACK_ID, f.EPISODE_ID, f.VERDICT, f.NOTE,
                   e.ACTION, e.SEVERITY, e.LESSONS_USED
            FROM {self.cfg.table("FEEDBACK")} f
            JOIN {self.cfg.table("EPISODES")} e ON e.EPISODE_ID = f.EPISODE_ID
            WHERE f.PROCESSED_AT IS NULL
            ORDER BY f.CREATED_AT
            LIMIT 500
            """
        )
        if not pending:
            log.info("no unprocessed feedback")
            return {"processed": 0, "wins": 0, "losses": 0}

        wins = losses = 0
        for row in pending:
            lessons = _as_list(row["LESSONS_USED"])
            outcome = _verdict_to_outcome(row["VERDICT"], row["ACTION"])
            if lessons and outcome in ("WIN", "LOSS"):
                column = "WIN_COUNT" if outcome == "WIN" else "LOSS_COUNT"
                placeholders = ", ".join(f"%(l{i})s" for i in range(len(lessons)))
                params = {f"l{i}": lid for i, lid in enumerate(lessons)}
                self.db.execute(
                    f"""
                    UPDATE {self.cfg.table("LESSONS")}
                    SET {column} = {column} + 1, UPDATED_AT = SYSDATE()
                    WHERE LESSON_ID IN ({placeholders})
                    """,
                    params,
                )
                wins += outcome == "WIN"
                losses += outcome == "LOSS"

            # A NOISE verdict on something we paged about is the clearest
            # possible instruction: stop paging about this.
            if row["VERDICT"] == "NOISE" and row["ACTION"] == "ALERTED":
                fp = self.db.scalar(
                    f"SELECT FINGERPRINT FROM {self.cfg.table('EPISODES')} "
                    "WHERE EPISODE_ID = %(id)s",
                    {"id": row["EPISODE_ID"]},
                )
                if fp:
                    self.memory.suppress(
                        fp,
                        reason=f"human marked episode {row['EPISODE_ID']} as noise",
                        hours=24 * 7,
                    )
                    log.info("suppressed %s for a week on human NOISE verdict", fp)

            self.db.execute(
                f"""
                UPDATE {self.cfg.table("FEEDBACK")}
                SET PROCESSED_AT = SYSDATE()
                WHERE FEEDBACK_ID = %(id)s
                """,
                {"id": row["FEEDBACK_ID"]},
            )

        log.info("credit assignment: %d verdicts, %d wins, %d losses", len(pending), wins, losses)
        return {"processed": len(pending), "wins": wins, "losses": losses}

    # -- phase 2: distillation ---------------------------------------------

    def _distil(self, lookback_hours: int) -> dict[str, Any]:
        episodes = self.db.query(
            f"""
            SELECT e.EPISODE_ID, e.CREATED_AT, e.SOURCE, e.SEVERITY, e.ACTION,
                   e.TITLE, e.SUMMARY, e.LIKELY_CAUSE, e.OCCURRENCES,
                   f.VERDICT, f.NOTE
            FROM {self.cfg.table("EPISODES")} e
            LEFT JOIN {self.cfg.table("FEEDBACK")} f ON f.EPISODE_ID = e.EPISODE_ID
            WHERE e.CREATED_AT > DATEADD('hour', -%(hours)s, SYSDATE())
              -- Only decisions the model actually made. A suppressed signature
              -- writes an episode every cycle without any inference, and a
              -- failed triage writes a fallback; left in, those flood the
              -- sample and the model ends up learning from its own mutes and
              -- its own outages. A human verdict always earns the row a place.
              AND (
                    f.VERDICT IS NOT NULL
                    OR (e.EVIDENCE:suppression IS NULL
                        AND COALESCE(e.EVIDENCE:degraded::BOOLEAN, FALSE) = FALSE)
              )
            ORDER BY
                -- Reviewed episodes first: human-labelled data is worth far
                -- more than unlabelled volume.
                IFF(f.VERDICT IS NULL, 1, 0),
                e.CREATED_AT DESC
            LIMIT 60
            """,
            {"hours": lookback_hours},
        )
        if len(episodes) < 3:
            log.info("only %d episodes in window; too thin to distil", len(episodes))
            return {"proposed": 0, "created": 0, "deduplicated": 0, "reason": "insufficient data"}

        existing = self.db.query(
            f"""
            SELECT LESSON_ID, KIND, PATTERN, LESSON
            FROM {self.cfg.table("LESSONS")}
            WHERE ACTIVE = TRUE
            ORDER BY UPDATED_AT DESC
            LIMIT 40
            """
        )

        payload = {
            "episodes": [
                {
                    "episode_id": e["EPISODE_ID"],
                    "when": str(e["CREATED_AT"]),
                    "source": e["SOURCE"],
                    "severity": e["SEVERITY"],
                    "action_taken": e["ACTION"],
                    "title": e["TITLE"],
                    "summary": (e["SUMMARY"] or "")[:600],
                    "likely_cause": (e["LIKELY_CAUSE"] or "")[:400],
                    "occurrences": e["OCCURRENCES"],
                    "human_verdict": e["VERDICT"],
                    "human_note": e["NOTE"],
                }
                for e in episodes
            ],
            "existing_lessons": [
                {"lesson_id": x["LESSON_ID"], "kind": x["KIND"],
                 "pattern": x["PATTERN"], "lesson": x["LESSON"]}
                for x in existing
            ],
        }

        try:
            reply = self.cortex.complete_json(
                REFLECT_SYSTEM,
                [{"role": "user", "content": json.dumps(payload, default=str, indent=2)}],
                max_tokens=4096,
            )
        except Exception as exc:  # noqa: BLE001 - reflection failing is not fatal
            log.exception("distillation failed")
            return {"proposed": 0, "created": 0, "deduplicated": 0, "error": str(exc)}

        proposed = reply.get("lessons")
        if not isinstance(proposed, list):
            proposed = []
        log.info("model proposed %d lesson(s): %s", len(proposed), reply.get("reasoning", ""))

        created = deduped = rejected = 0
        for item in proposed:
            if not isinstance(item, dict):
                rejected += 1
                continue
            try:
                result = self.memory.record_lesson(
                    kind=str(item.get("kind", "")),
                    pattern=str(item.get("pattern", "")),
                    lesson=str(item.get("lesson", "")),
                    rationale=str(item.get("rationale", "")),
                    source="reflection",
                    confidence=clamp(item.get("confidence", 0.4), 0.1, 0.8, default=0.4),
                )
            except (ValueError, TypeError) as exc:
                log.warning("rejected malformed lesson: %s", exc)
                rejected += 1
                continue
            if result["status"] == "created":
                created += 1
            else:
                deduped += 1

        return {
            "proposed": len(proposed),
            "created": created,
            "deduplicated": deduped,
            "rejected": rejected,
            "reasoning": reply.get("reasoning", ""),
        }

    # -- phase 3: retirement -----------------------------------------------

    def _retire(self) -> dict[str, Any]:
        """Deactivate lessons that have been shown wrong enough times.

        The evidence threshold matters: without it, a single unlucky verdict
        would retire a good lesson.
        """
        rows = self.db.query(
            f"""
            SELECT LESSON_ID, PATTERN, WIN_COUNT, LOSS_COUNT, EFFECTIVE_CONFIDENCE
            FROM {self.cfg.table("LESSONS_SCORED")}
            WHERE ACTIVE = TRUE
              AND (WIN_COUNT + LOSS_COUNT) >= %(min_evidence)s
              AND EFFECTIVE_CONFIDENCE < %(floor)s
            """,
            {
                "min_evidence": MIN_EVIDENCE_TO_RETIRE,
                "floor": self.cfg.min_lesson_confidence,
            },
        )
        for row in rows:
            self.db.execute(
                f"""
                UPDATE {self.cfg.table("LESSONS")}
                SET ACTIVE = FALSE, UPDATED_AT = SYSDATE()
                WHERE LESSON_ID = %(id)s
                """,
                {"id": row["LESSON_ID"]},
            )
            log.info(
                "retired lesson %s (%d wins / %d losses, confidence %.2f): %s",
                row["LESSON_ID"], row["WIN_COUNT"], row["LOSS_COUNT"],
                row["EFFECTIVE_CONFIDENCE"], row["PATTERN"][:80],
            )
        return {"retired": len(rows), "lesson_ids": [r["LESSON_ID"] for r in rows]}


def _verdict_to_outcome(verdict: str, action: str) -> str:
    """Was the decision that cited these lessons right or wrong?"""
    verdict, action = verdict.upper(), (action or "").upper()
    if verdict == "USEFUL":
        return "WIN" if action == "ALERTED" else "NEUTRAL"
    if verdict == "NOISE":
        return "LOSS" if action == "ALERTED" else "WIN"
    if verdict == "MISSED":
        # We stayed quiet and should not have.
        return "LOSS" if action in ("SUPPRESSED", "WATCHED") else "NEUTRAL"
    if verdict == "WRONG_SEVERITY":
        return "LOSS"
    return "NEUTRAL"


def _as_list(value: Any) -> list[str]:
    """LESSONS_USED comes back as a JSON string from the VARIANT column."""
    if value is None:
        return []
    if isinstance(value, list):
        return [str(v) for v in value]
    try:
        parsed = json.loads(value)
        return [str(v) for v in parsed] if isinstance(parsed, list) else []
    except (json.JSONDecodeError, TypeError):
        return []
