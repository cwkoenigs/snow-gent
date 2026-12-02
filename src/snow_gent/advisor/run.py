"""One advisor pass: read what ran, learn from it, write down what it suggests.

Shaped like `runner.run_once` on purpose — a row in ADVISOR_PASSES for every
pass, FAILED recorded rather than raised — so the two halves of the system can
be operated the same way.
"""

from __future__ import annotations

import logging
from typing import Any

from ..config import Config
from ..db import Db
from .sizing import SizingModel, size_index
from .store import AdvisorStore

log = logging.getLogger(__name__)

# Statements from the last week are re-read on every pass. Cheap, idempotent,
# and it means a missed day costs nothing.
INGEST_DAYS = 7


class Advisor:
    def __init__(self, db: Db, cfg: Config) -> None:
        self.cfg = cfg
        self.store = AdvisorStore(db, cfg)

    def run(self, *, backfill_days: int | None = None) -> dict[str, Any]:
        pass_id = self.store.start_pass()
        summary: dict[str, Any] = {
            "pass_id": pass_id, "runs_used": 0, "jobs_seen": 0,
            "recommendations": 0, "changes": 0, "experiments": 0,
        }
        try:
            self.store.ingest(max(int(backfill_days or INGEST_DAYS), 1))
            observations, identity = self.store.load_runs()

            # Rebuilt from the log every pass rather than updated in place.
            # There is no model state to corrupt, drift, or migrate, and the
            # same rows always give the same answer.
            model = SizingModel(self.cfg.advisor_time_value)
            summary["runs_used"] = model.fit(observations)
            summary["jobs_seen"] = len(model.stats)
            summary["noise_sigma"] = round(model.noise.sigma, 4)

            max_size = size_index(self.cfg.advisor_max_size)
            items = []
            for key in sorted(model.stats):
                rec = model.recommend(key, max_size=max_size if max_size is not None else 0)
                if rec is not None:
                    items.append((identity[key], rec))

            self.store.write_recommendations(pass_id, items)
            summary["recommendations"] = len(items)
            summary["changes"] = sum(1 for _, r in items if r.kind == "CHANGE")
            summary["experiments"] = sum(1 for _, r in items if r.explore_size)
            # Best-effort. The map is useful on its own, but it depends on
            # ACCESS_HISTORY and scans a month of it; a pass that produced good
            # recommendations must not be recorded as failed because of it.
            try:
                self.store.refresh_footprint()
                summary["footprint_refreshed"] = True
            except Exception:  # noqa: BLE001
                log.exception("could not refresh the project footprint snapshot")
                summary["footprint_refreshed"] = False

            self.store.finish_pass(pass_id, "OK", summary)
            log.info(
                "advisor pass %s: %d runs, %d jobs, %d recommendations "
                "(%d changes, %d experiments)",
                pass_id, summary["runs_used"], summary["jobs_seen"],
                summary["recommendations"], summary["changes"], summary["experiments"],
            )
        except Exception as exc:  # noqa: BLE001 - a failed pass must be recorded
            log.exception("advisor pass %s failed", pass_id)
            summary["error"] = f"{type(exc).__name__}: {exc}"
            self.store.finish_pass(pass_id, "FAILED", summary)
        return summary
