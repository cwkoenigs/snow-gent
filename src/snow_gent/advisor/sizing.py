"""The first decision the advisor learns: which warehouse size a job should use.

Framed as a contextual bandit. The *context* is the job and how much data it
reads; the *arms* are the warehouse sizes; the *reward* is the negative of what
a run cost, in credits, counting the time someone waited for it.

What is learned is each job's response curve — how its runtime changes with
size — because that is the thing nobody on a large account can hold in their
head. Some jobs halve their runtime with every size step and cost the same on
any warehouse. Some barely speed up at all and are simply being overpaid for.
You cannot tell which is which without running them at more than one size.

Three decisions in the model design that are easy to undo by accident:

1. **Size effects are estimated within a job, never across jobs.** Heavy jobs
   are put on big warehouses, so across the fleet "bigger warehouse" goes with
   "longer runtime". A model that pooled jobs naively would learn that scaling
   up slows things down. Every feature that carries the size effect is
   therefore centred on its own job's mean before fitting (a fixed-effects
   regression), so only a job run at *different* sizes informs the slope.

2. **The target is log runtime.** Runtimes span five orders of magnitude and
   noise is proportional, not additive. In log space one size step is a roughly
   constant shift, which is what makes a linear model adequate.

3. **A recommendation and an experiment are different outputs.** "Move to
   Small" is only issued for a size this job has actually run on. "Try Small
   once" is issued for a size it has not, when the *optimistic* estimate looks
   good. Merging the two would mean either never exploring or recommending on
   a guess.
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from dataclasses import dataclass, field

from .bandit import LinearModel, NoiseEstimate

# Standard warehouse sizes, smallest first. Each step doubles the credit rate.
SIZES = (
    "X-Small", "Small", "Medium", "Large", "X-Large",
    "2X-Large", "3X-Large", "4X-Large", "5X-Large", "6X-Large",
)

_ALIASES = {
    "XSMALL": 0, "XS": 0,
    "SMALL": 1, "S": 1,
    "MEDIUM": 2, "M": 2,
    "LARGE": 3, "L": 3,
    "XLARGE": 4, "XL": 4,
    "2XLARGE": 5, "XXLARGE": 5, "X2LARGE": 5, "2XL": 5,
    "3XLARGE": 6, "XXXLARGE": 6, "X3LARGE": 6, "3XL": 6,
    "4XLARGE": 7, "X4LARGE": 7, "4XL": 7,
    "5XLARGE": 8, "X5LARGE": 8, "5XL": 8,
    "6XLARGE": 9, "X6LARGE": 9, "6XL": 9,
}

# How many widths of optimism an untried size is given when looking for an
# experiment worth running. Higher explores more.
EXPLORATION = 1.0

# The widest predictive spread (in log-seconds) at which a size may be
# *recommended*. 0.35 is roughly "runtime known to within +/- 40%".
MAX_WIDTH_TO_RECOMMEND = 0.35

# A change has to be worth at least this fraction of the current cost. Below
# it the difference is inside the noise and the churn is not worth it.
MIN_SAVING = 0.05

# Runs before a job gets any recommendation at all.
MIN_RUNS = 5


def size_index(name: str | None) -> int | None:
    """Map any spelling Snowflake uses ('X-Small', 'XSMALL', 'xs') to an index."""
    if not name:
        return None
    return _ALIASES.get(re.sub(r"[^A-Z0-9]", "", str(name).upper()))


def credits_per_hour(index: int) -> float:
    return float(2**index)


@dataclass(frozen=True)
class Observation:
    """One completed run of one job on one warehouse."""

    key: str            # project/job/warehouse — the thing a curve is learned for
    size: int           # index into SIZES
    seconds: float      # execution time, summed over the run's statements
    gb_scanned: float

    @property
    def usable(self) -> bool:
        return (
            0 <= self.size < len(SIZES)
            and math.isfinite(self.seconds) and self.seconds > 0
            and math.isfinite(self.gb_scanned) and self.gb_scanned >= 0
        )


@dataclass(frozen=True)
class Estimate:
    size: str
    seconds: float      # median expected runtime
    credits: float      # compute cost of one run
    objective: float    # credits + the value of the time spent waiting
    width: float        # predictive spread in log-seconds; lower is surer


@dataclass(frozen=True)
class Recommendation:
    key: str
    kind: str                   # KEEP | CHANGE
    current_size: str
    recommended_size: str
    explore_size: str | None    # a size worth one trial run, if any
    saving_fraction: float      # of the current objective; 0 for KEEP
    runs: int
    estimates: list[Estimate]
    rationale: str


def _features(size: int, gb: float) -> list[float]:
    """Everything that carries the effect of size and volume on log runtime.

    u, u^2      the response to size, with curvature: speed-up tails off once a
                job is no longer limited by compute.
    g           more data, more time.
    u * g       large scans benefit more from a larger warehouse.
    """
    u = float(size)
    g = math.log1p(max(gb, 0.0))
    return [u, u * u, g, u * g]


@dataclass
class _JobStats:
    n: int = 0
    feature_sum: list[float] = field(default_factory=lambda: [0.0] * 4)
    sizes: set[int] = field(default_factory=set)
    gb: list[float] = field(default_factory=list)
    last_size: int = 0

    @property
    def mean(self) -> list[float]:
        return [s / self.n for s in self.feature_sum]


class SizingModel:
    """Fleet-wide size and volume effects, plus a level and slope per job."""

    def __init__(self, time_value_credits_per_hour: float = 1.0) -> None:
        if not math.isfinite(time_value_credits_per_hour) or time_value_credits_per_hour < 0:
            raise ValueError("time value must be a non-negative, finite number")
        self.time_value = time_value_credits_per_hour
        # Weak priors on the fleet-wide effects: with thousands of runs behind
        # them the data should decide. Slightly firmer on the two curvature
        # terms, which are the easiest to overfit from a handful of sizes.
        self.shared = LinearModel(prior_precision=[0.1, 1.0, 0.1, 1.0])
        self.jobs: dict[str, LinearModel] = {}
        self.stats: dict[str, _JobStats] = defaultdict(_JobStats)
        self.noise = NoiseEstimate()

    # -- learning ----------------------------------------------------------

    def fit(self, observations: list[Observation]) -> int:
        """Learn from a log of runs, oldest first. Returns how many were used.

        Deterministic: the same log always produces the same model, so a
        recommendation can be reproduced from ADVISOR_JOB_RUNS alone.
        """
        runs = [o for o in observations if o.usable]

        for o in runs:
            stats = self.stats[o.key]
            stats.n += 1
            for i, value in enumerate(_features(o.size, o.gb_scanned)):
                stats.feature_sum[i] += value
            stats.sizes.add(o.size)
            stats.gb.append(o.gb_scanned)
            stats.last_size = o.size

        # Pass 1 — fleet-wide effects from within-job variation only. Both
        # sides are centred on the job's own means, which removes everything
        # constant about a job, including whatever made someone choose its
        # warehouse in the first place.
        log_sum: dict[str, float] = defaultdict(float)
        for o in runs:
            log_sum[o.key] += math.log(o.seconds)
        for o in runs:
            stats = self.stats[o.key]
            y_centred = math.log(o.seconds) - log_sum[o.key] / stats.n
            self.shared.update(self._centred(o.key, o.size, o.gb_scanned), y_centred)

        # Pass 2 — each job's own level, and how its slope departs from the
        # fleet's. Scored prequentially for the noise estimate: predict, then
        # learn. The first couple of runs per job are not scored, because
        # nothing is known about a job's level before it has run.
        seen: dict[str, int] = defaultdict(int)
        for o in runs:
            y = math.log(o.seconds)
            if seen[o.key] >= 2:
                self.noise.observe(y - self._mean(o.key, o.size, o.gb_scanned))
            job = self._job(o.key)
            residual = y - self.shared.predict(self._centred(o.key, o.size, o.gb_scanned))
            job.update(self._job_features(o.key, o.size), residual)
            seen[o.key] += 1

        return len(runs)

    def _job(self, key: str) -> LinearModel:
        if key not in self.jobs:
            # Level: effectively unconstrained — jobs run from milliseconds to
            # hours. Slope deviation: held near zero, so a job is assumed to
            # scale like the fleet until its own runs say otherwise.
            self.jobs[key] = LinearModel(prior_precision=[0.01, 2.0])
        return self.jobs[key]

    def _centred(self, key: str, size: int, gb: float) -> list[float]:
        mean = self.stats[key].mean
        return [x - m for x, m in zip(_features(size, gb), mean, strict=True)]

    def _job_features(self, key: str, size: int) -> list[float]:
        return [1.0, float(size) - self.stats[key].mean[0]]

    def _mean(self, key: str, size: int, gb: float) -> float:
        shared = self.shared.predict(self._centred(key, size, gb))
        return shared + self._job(key).predict(self._job_features(key, size))

    def _width(self, key: str, size: int, gb: float) -> float:
        shared = self.shared.width(self._centred(key, size, gb))
        own = self._job(key).width(self._job_features(key, size))
        return self.noise.sigma * math.sqrt(shared * shared + own * own)

    # -- deciding ----------------------------------------------------------

    def objective(self, size: int, seconds: float) -> tuple[float, float]:
        """(credits, credits + value of the wait) for one run."""
        hours = seconds / 3600.0
        credits = credits_per_hour(size) * hours
        return credits, credits + self.time_value * hours

    def recommend(self, key: str, *, max_size: int = len(SIZES) - 1) -> Recommendation | None:
        stats = self.stats.get(key)
        if stats is None or stats.n < MIN_RUNS:
            return None

        current = stats.last_size
        gb = sorted(stats.gb[-10:])[len(stats.gb[-10:]) // 2]   # recent median volume
        top = max(min(max_size, len(SIZES) - 1), 0)
        candidates = sorted(set(range(top + 1)) | {current})

        estimates: dict[int, Estimate] = {}
        optimistic: dict[int, float] = {}
        for size in candidates:
            mean, width = self._mean(key, size, gb), self._width(key, size, gb)
            seconds = math.exp(mean)
            credits, objective = self.objective(size, seconds)
            estimates[size] = Estimate(SIZES[size], seconds, credits, objective, width)
            optimistic[size] = self.objective(size, math.exp(mean - EXPLORATION * width))[1]

        def nearest(sizes: list[int], score) -> int:
            # Ties go to the size closest to where the job already runs.
            return min(sizes, key=lambda s: (score(s), abs(s - current)))

        # A size can only be *recommended* if this job has actually run on it.
        # The fleet-wide curve says how jobs scale on average, and jobs differ
        # by a factor of several; using it to move a job to a size it has never
        # touched would be a guess presented as a finding. What the fleet curve
        # is good for is choosing which untried size is worth one trial, below.
        confident = [
            s for s in candidates
            if s in stats.sizes and estimates[s].width <= MAX_WIDTH_TO_RECOMMEND
        ]
        if current not in confident:
            confident.append(current)
        best = nearest(confident, lambda s: estimates[s].objective)

        now = estimates[current].objective
        saving = (now - estimates[best].objective) / now if now > 0 else 0.0
        if best == current or saving < MIN_SAVING:
            best, saving, kind = current, 0.0, "KEEP"
        else:
            kind = "CHANGE"

        # An experiment: a size that would be clearly better if things go as
        # well as they plausibly could, but that is not yet known well enough
        # to recommend. Limited to one step outside what the job has actually
        # run on — an untested jump of several sizes is a gamble, not a trial.
        reachable = [
            s for s in candidates
            if min(stats.sizes) - 1 <= s <= max(stats.sizes) + 1 and s not in stats.sizes
        ]
        explore = None
        if reachable:
            trial = nearest(reachable, lambda s: optimistic[s])
            if optimistic[trial] < estimates[best].objective * (1 - MIN_SAVING):
                explore = trial

        return Recommendation(
            key=key,
            kind=kind,
            current_size=SIZES[current],
            recommended_size=SIZES[best],
            explore_size=SIZES[explore] if explore is not None else None,
            saving_fraction=saving,
            runs=stats.n,
            estimates=[estimates[s] for s in candidates],
            rationale=_explain(kind, estimates, current, best, explore, stats, saving),
        )


def _explain(
    kind: str, estimates: dict[int, Estimate], current: int, best: int,
    explore: int | None, stats: _JobStats, saving: float,
) -> str:
    """One or two sentences a person can check against their own knowledge."""
    sizes = ", ".join(SIZES[s] for s in sorted(stats.sizes))
    now = estimates[current]
    parts = [f"{stats.n} runs observed on {sizes}."]
    if kind == "CHANGE":
        to = estimates[best]
        parts.append(
            f"Expected {to.seconds:.0f}s and {to.credits:.4f} credits per run on {to.size}, "
            f"against {now.seconds:.0f}s and {now.credits:.4f} on {now.size}: "
            f"{saving:.0%} better once waiting time is counted."
        )
    else:
        parts.append(
            f"{now.size} is the best size there is evidence for "
            f"({now.seconds:.0f}s, {now.credits:.4f} credits per run)."
        )
    if explore is not None:
        trial = estimates[explore]
        parts.append(
            f"{trial.size} could be better but has too little evidence to recommend; "
            "one trial run would settle it."
        )
    return " ".join(parts)
