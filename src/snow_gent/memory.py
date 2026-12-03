"""The learning loop.

Three mechanisms, in increasing order of sophistication:

1. FINGERPRINT_STATS — deterministic frequency/recency priors. Free, exact,
   and they answer "have we seen this before?" without any inference.

2. LESSONS — natural-language rules retrieved by vector similarity to the error
   being triaged, and injected into the triage prompt. This is what lets the
   agent apply "the 02:00 reload always throws this" to a *differently worded*
   instance of the same situation.

3. Credit assignment — every episode records which lessons it cited. When a
   human marks that episode USEFUL or NOISE, the verdict propagates to those
   lessons as a win or a loss. Effective confidence is recomputed from the
   win/loss record, so a lesson that keeps producing bad calls sinks below the
   retrieval floor on its own. Nothing has to be manually pruned.

The retrieval floor is the important guardrail: without it, one bad distilled
lesson would keep re-entering prompts forever.
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass
from typing import Any

from snow_core.db import Db

from .config import Config
from .cortex import Cortex

log = logging.getLogger(__name__)

VALID_KINDS = {"SUPPRESS", "ESCALATE", "CONTEXT", "RUNBOOK"}


def bounded_json(value: Any, limit: int) -> str:
    """Serialise for a VARIANT column, staying valid JSON under `limit` chars.

    Slicing the serialised string (`json.dumps(x)[:limit]`) is the obvious way
    to bound it and is wrong: the cut lands mid-token, PARSE_JSON rejects the
    remainder, and the INSERT fails. For EVIDENCE that failure used to take the
    whole cycle with it — on exactly the oversized error that needed recording.
    """
    text = json.dumps(value, default=str)
    if len(text) <= limit:
        return text
    # The preview is re-escaped when embedded, which can at most double it.
    preview = text[: max(limit // 2 - 100, 0)]
    return json.dumps({"truncated": True, "original_chars": len(text), "preview": preview})


@dataclass
class Lesson:
    lesson_id: str
    kind: str
    pattern: str
    lesson: str
    rationale: str
    confidence: float
    wins: int
    losses: int
    similarity: float = 0.0

    def to_prompt(self) -> dict[str, Any]:
        return {
            "lesson_id": self.lesson_id,
            "kind": self.kind,
            "applies_to": self.pattern,
            "guidance": self.lesson,
            "why": self.rationale,
            "confidence": round(self.confidence, 2),
            "track_record": f"{self.wins} correct / {self.losses} incorrect",
            "similarity": round(self.similarity, 3),
        }


class Memory:
    def __init__(self, db: Db, cfg: Config, cortex: Cortex) -> None:
        self.db = db
        self.cfg = cfg
        self.cortex = cortex

    # -- retrieval ---------------------------------------------------------

    def recall(self, query_text: str, *, limit: int | None = None) -> list[Lesson]:
        """Retrieve lessons semantically similar to the error being triaged.

        Filters on EFFECTIVE_CONFIDENCE, not raw confidence, so demoted lessons
        drop out automatically.
        """
        limit = limit or self.cfg.max_lessons_retrieved
        # The similarity filter lives in an outer query rather than QUALIFY:
        # Snowflake's QUALIFY requires a window function in the expression.
        sql = f"""
            SELECT * FROM (
                SELECT
                    LESSON_ID, KIND, PATTERN, LESSON, RATIONALE,
                    EFFECTIVE_CONFIDENCE, WIN_COUNT, LOSS_COUNT,
                    VECTOR_COSINE_SIMILARITY(
                        EMBEDDING,
                        {self.cortex.embed_sql("query_text")}
                    ) AS SIMILARITY
                FROM {self.cfg.table("LESSONS_SCORED")}
                WHERE ACTIVE = TRUE
                  AND EMBEDDING IS NOT NULL
                  AND EFFECTIVE_CONFIDENCE >= %(floor)s
            )
            WHERE SIMILARITY IS NOT NULL
            ORDER BY SIMILARITY DESC
            LIMIT {int(limit)}
        """
        rows = self.db.query(
            sql, {"query_text": query_text[:2000], "floor": self.cfg.min_lesson_confidence}
        )
        lessons = [
            Lesson(
                lesson_id=r["LESSON_ID"],
                kind=r["KIND"],
                pattern=r["PATTERN"],
                lesson=r["LESSON"],
                rationale=r["RATIONALE"] or "",
                confidence=float(r["EFFECTIVE_CONFIDENCE"]),
                wins=int(r["WIN_COUNT"] or 0),
                losses=int(r["LOSS_COUNT"] or 0),
                similarity=float(r["SIMILARITY"] or 0.0),
            )
            for r in rows
        ]
        if lessons:
            self._bump_hits([lesson.lesson_id for lesson in lessons])
        return lessons

    def _bump_hits(self, lesson_ids: list[str]) -> None:
        placeholders = ", ".join(f"%(id{i})s" for i in range(len(lesson_ids)))
        params = {f"id{i}": lid for i, lid in enumerate(lesson_ids)}
        self.db.execute(
            f"""
            UPDATE {self.cfg.table("LESSONS")}
            SET HIT_COUNT = HIT_COUNT + 1
            WHERE LESSON_ID IN ({placeholders})
            """,
            params,
        )

    # -- writing -----------------------------------------------------------

    def record_lesson(
        self,
        *,
        kind: str,
        pattern: str,
        lesson: str,
        rationale: str = "",
        source: str = "reflection",
        confidence: float = 0.5,
        dedupe_threshold: float = 0.93,
    ) -> dict[str, Any]:
        """Insert a lesson, unless a near-duplicate already exists.

        Deduplication is essential: without it, every reflection pass would
        re-derive the same insight in slightly different words until the
        retrieval set was entirely redundant paraphrases of one idea.
        """
        kind = kind.upper()
        if kind not in VALID_KINDS:
            raise ValueError(f"kind must be one of {sorted(VALID_KINDS)}, got {kind!r}")
        if not pattern.strip() or not lesson.strip():
            raise ValueError("pattern and lesson must both be non-empty")

        text = f"{pattern} :: {lesson}"
        existing = self.db.query(
            f"""
            SELECT * FROM (
                SELECT LESSON_ID, PATTERN, LESSON,
                       VECTOR_COSINE_SIMILARITY(
                           EMBEDDING, {self.cortex.embed_sql("text")}
                       ) AS SIMILARITY
                FROM {self.cfg.table("LESSONS")}
                WHERE ACTIVE = TRUE AND EMBEDDING IS NOT NULL
            )
            WHERE SIMILARITY >= %(threshold)s
            ORDER BY SIMILARITY DESC
            LIMIT 1
            """,
            {"text": text, "threshold": dedupe_threshold},
        )
        if existing:
            match = existing[0]
            log.info(
                "lesson deduplicated against %s (similarity %.3f)",
                match["LESSON_ID"],
                match["SIMILARITY"],
            )
            # Reinforce rather than duplicate: an independently re-derived
            # lesson is evidence the original was right.
            self.db.execute(
                f"""
                UPDATE {self.cfg.table("LESSONS")}
                SET CONFIDENCE = LEAST(0.95, CONFIDENCE + 0.05), UPDATED_AT = SYSDATE()
                WHERE LESSON_ID = %(id)s
                """,
                {"id": match["LESSON_ID"]},
            )
            return {
                "status": "deduplicated",
                "lesson_id": match["LESSON_ID"],
                "similarity": round(float(match["SIMILARITY"]), 3),
            }

        lesson_id = f"L-{uuid.uuid4().hex[:12]}"
        self.db.execute(
            f"""
            INSERT INTO {self.cfg.table("LESSONS")}
                (LESSON_ID, KIND, PATTERN, LESSON, RATIONALE, SOURCE, CONFIDENCE, EMBEDDING)
            SELECT %(id)s, %(kind)s, %(pattern)s, %(lesson)s, %(rationale)s,
                   %(source)s, %(confidence)s, {self.cortex.embed_sql("text")}
            """,
            {
                "id": lesson_id,
                "kind": kind,
                "pattern": pattern,
                "lesson": lesson,
                "rationale": rationale,
                "source": source,
                "confidence": confidence,
                "text": text,
            },
        )
        log.info("recorded new lesson %s (%s)", lesson_id, kind)
        return {"status": "created", "lesson_id": lesson_id}

    # -- fingerprint priors -------------------------------------------------

    def fingerprint_history(self, fingerprint: str) -> dict[str, Any] | None:
        rows = self.db.query(
            f"""
            SELECT FINGERPRINT, SOURCE, SAMPLE_MESSAGE, FIRST_SEEN, LAST_SEEN,
                   TOTAL_SEEN, TIMES_ALERTED, TIMES_SUPPRESSED
            FROM {self.cfg.table("FINGERPRINT_STATS")}
            WHERE FINGERPRINT = %(fp)s
            """,
            {"fp": fingerprint},
        )
        if not rows:
            return None
        r = rows[0]
        return {
            "fingerprint": r["FINGERPRINT"],
            "first_seen": str(r["FIRST_SEEN"]),
            "last_seen": str(r["LAST_SEEN"]),
            "total_seen": int(r["TOTAL_SEEN"] or 0),
            "times_alerted": int(r["TIMES_ALERTED"] or 0),
            "times_suppressed": int(r["TIMES_SUPPRESSED"] or 0),
            "is_new": False,
        }

    def upsert_fingerprint(
        self, fingerprint: str, source: str, sample: str, occurrences: int
    ) -> None:
        self.db.execute(
            f"""
            MERGE INTO {self.cfg.table("FINGERPRINT_STATS")} t
            USING (SELECT %(fp)s AS FINGERPRINT) s
              ON t.FINGERPRINT = s.FINGERPRINT
            WHEN MATCHED THEN UPDATE SET
                LAST_SEEN  = SYSDATE(),
                TOTAL_SEEN = t.TOTAL_SEEN + %(n)s,
                UPDATED_AT = SYSDATE()
            WHEN NOT MATCHED THEN INSERT
                (FINGERPRINT, SOURCE, SAMPLE_MESSAGE, FIRST_SEEN, LAST_SEEN, TOTAL_SEEN)
                VALUES (%(fp)s, %(source)s, %(sample)s, SYSDATE(), SYSDATE(), %(n)s)
            """,
            {"fp": fingerprint, "source": source, "sample": sample[:2000], "n": occurrences},
        )

    def record_outcome(self, fingerprint: str, action: str) -> None:
        column = {
            "ALERTED": "TIMES_ALERTED",
            "SUPPRESSED": "TIMES_SUPPRESSED",
        }.get(action.upper())
        if not column:
            return
        self.db.execute(
            f"""
            UPDATE {self.cfg.table("FINGERPRINT_STATS")}
            SET {column} = {column} + 1, UPDATED_AT = SYSDATE()
            WHERE FINGERPRINT = %(fp)s
            """,
            {"fp": fingerprint},
        )

    # -- suppressions -------------------------------------------------------

    def is_suppressed(self, fingerprint: str) -> dict[str, Any] | None:
        rows = self.db.query(
            f"""
            SELECT FINGERPRINT, REASON, SUPPRESS_UNTIL
            FROM {self.cfg.table("SUPPRESSIONS")}
            WHERE FINGERPRINT = %(fp)s
              AND (SUPPRESS_UNTIL IS NULL OR SUPPRESS_UNTIL > SYSDATE())
            """,
            {"fp": fingerprint},
        )
        return rows[0] if rows else None

    def suppress(self, fingerprint: str, reason: str, hours: int | None = None) -> None:
        """Mute a fingerprint for `hours`, or indefinitely when `hours` is None.

        Extends, never shortens. A week-long mute written by a NOISE verdict
        must not quietly replace an indefinite one a human set by hand; the
        only way to cut a mute short is to edit SUPPRESSIONS deliberately.
        """
        self.db.execute(
            f"""
            MERGE INTO {self.cfg.table("SUPPRESSIONS")} t
            USING (SELECT %(fp)s AS FINGERPRINT) s
              ON t.FINGERPRINT = s.FINGERPRINT
            WHEN MATCHED THEN UPDATE SET
                REASON = %(reason)s,
                SUPPRESS_UNTIL = IFF(
                    %(hours)s IS NULL OR t.SUPPRESS_UNTIL IS NULL,
                    NULL,
                    GREATEST(t.SUPPRESS_UNTIL, DATEADD('hour', %(hours)s, SYSDATE()))
                )
            WHEN NOT MATCHED THEN INSERT (FINGERPRINT, REASON, SUPPRESS_UNTIL)
                VALUES (%(fp)s, %(reason)s,
                        IFF(%(hours)s IS NULL, NULL, DATEADD('hour', %(hours)s, SYSDATE())))
            """,
            {"fp": fingerprint, "reason": reason, "hours": hours},
        )

    def recently_alerted(self, fingerprint: str) -> dict[str, Any] | None:
        """Dedupe guard: did we already page on this fingerprint recently?

        In dry-run mode a DRY_RUN alert counts as a page. Dry run exists so a
        human can read a day of ALERTS and judge what going live would feel
        like; if nothing ever deduplicated, that record would show the same
        signature "paging" every cycle and say nothing about real volume.
        Live mode counts only SENT, so a dry-run rehearsal never swallows the
        first real page after the switch, and a FAILED send is retried.
        """
        statuses = "('SENT', 'DRY_RUN')" if self.cfg.dry_run else "('SENT')"
        rows = self.db.query(
            f"""
            SELECT ALERT_ID, SENT_AT, SEVERITY, SUBJECT
            FROM {self.cfg.table("ALERTS")}
            WHERE FINGERPRINT = %(fp)s
              AND STATUS IN {statuses}
              AND SENT_AT > DATEADD('minute', -%(window)s, SYSDATE())
            ORDER BY SENT_AT DESC
            LIMIT 1
            """,
            {"fp": fingerprint, "window": self.cfg.dedupe_window_minutes},
        )
        return rows[0] if rows else None

    # -- episodes + feedback ------------------------------------------------

    def record_episode(
        self,
        *,
        run_id: str,
        fingerprint: str,
        source: str,
        severity: str,
        title: str,
        summary: str,
        likely_cause: str,
        action: str,
        confidence: float,
        occurrences: int,
        lessons_used: list[str],
        evidence: dict[str, Any],
    ) -> str:
        episode_id = f"E-{uuid.uuid4().hex[:12]}"
        self.db.execute(
            f"""
            INSERT INTO {self.cfg.table("EPISODES")}
                (EPISODE_ID, RUN_ID, FINGERPRINT, SOURCE, SEVERITY, TITLE, SUMMARY,
                 LIKELY_CAUSE, ACTION, CONFIDENCE, OCCURRENCES, LESSONS_USED, EVIDENCE)
            SELECT %(eid)s, %(run)s, %(fp)s, %(source)s, %(sev)s, %(title)s, %(summary)s,
                   %(cause)s, %(action)s, %(conf)s, %(occ)s,
                   PARSE_JSON(%(lessons)s), PARSE_JSON(%(evidence)s)
            """,
            {
                "eid": episode_id,
                "run": run_id,
                "fp": fingerprint,
                "source": source,
                "sev": severity,
                "title": title[:500],
                "summary": summary[:4000],
                "cause": likely_cause[:2000],
                "action": action,
                "conf": confidence,
                "occ": occurrences,
                "lessons": json.dumps(lessons_used),
                "evidence": bounded_json(evidence, 100_000),
            },
        )
        return episode_id

    def submit_feedback(
        self, episode_id: str, verdict: str, note: str = "", submitted_by: str = ""
    ) -> str:
        verdict = verdict.upper()
        valid = {"USEFUL", "NOISE", "MISSED", "WRONG_SEVERITY"}
        if verdict not in valid:
            raise ValueError(f"verdict must be one of {sorted(valid)}, got {verdict!r}")

        feedback_id = f"F-{uuid.uuid4().hex[:12]}"
        self.db.execute(
            f"""
            INSERT INTO {self.cfg.table("FEEDBACK")}
                (FEEDBACK_ID, EPISODE_ID, VERDICT, NOTE, SUBMITTED_BY)
            VALUES (%(fid)s, %(eid)s, %(verdict)s, %(note)s,
                    COALESCE(NULLIF(%(by)s, ''), CURRENT_USER()))
            """,
            {
                "fid": feedback_id,
                "eid": episode_id,
                "verdict": verdict,
                "note": note[:4000],
                "by": submitted_by,
            },
        )
        return feedback_id
