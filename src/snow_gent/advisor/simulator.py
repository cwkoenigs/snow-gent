"""A synthetic fleet of jobs, for checking that the learner actually learns.

There is no way to test a decision-maker against production: the only honest
measure of a recommendation is what would have happened under every size, and
reality shows one. So the learner is checked here, against jobs whose true
response curves are known, before it is pointed at real query history.

Each simulated job has a hidden curve

    seconds = overhead + work * volume / 2 ** (scaling * size)

`scaling` near 1 means the job halves with every size step and costs the same
anywhere; near 0 means extra compute is wasted on it. `overhead` is the part no
warehouse speeds up. The learner sees none of these — only the runtimes that
come out.

The fleet is built with the bias real fleets have: heavier jobs start on bigger
warehouses. A model that learned size effects across jobs instead of within
them would conclude that bigger is slower, and this is where that shows.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass

from .sizing import SIZES, Observation, SizingModel, credits_per_hour, size_index


@dataclass(frozen=True)
class SimJob:
    key: str
    work: float       # seconds of scalable work at X-Small, per unit volume
    overhead: float   # seconds no warehouse size removes
    scaling: float    # 0..1, how much of each doubling turns into speed
    gb: float         # typical volume scanned
    start_size: int

    def expected_seconds(self, size: int, gb: float | None = None) -> float:
        volume = math.log1p(self.gb if gb is None else gb) + 1.0
        return self.overhead + self.work * volume / 2 ** (self.scaling * size)

    def run(self, size: int, rng: random.Random, noise: float = 0.15) -> Observation:
        gb = self.gb * math.exp(rng.gauss(0.0, 0.2))
        seconds = self.expected_seconds(size, gb) * math.exp(rng.gauss(0.0, noise))
        return Observation(self.key, size, seconds, gb)


def make_fleet(n_jobs: int, rng: random.Random, max_size: int) -> list[SimJob]:
    jobs = []
    for i in range(n_jobs):
        work = math.exp(rng.uniform(math.log(30), math.log(6000)))
        # The confound: whoever set these up gave heavy jobs big warehouses,
        # with a size or two of slop in either direction.
        guess = round(math.log2(work / 30) / 2 + rng.uniform(-1.0, 1.5))
        jobs.append(
            SimJob(
                key=f"proj{i % 7}/job{i}/WH",
                work=work,
                overhead=rng.uniform(2.0, 40.0),
                scaling=rng.uniform(0.2, 1.0),
                gb=math.exp(rng.uniform(math.log(0.5), math.log(500))),
                start_size=min(max(guess, 0), max_size),
            )
        )
    return jobs


def true_objective(job: SimJob, size: int, time_value: float) -> float:
    hours = job.expected_seconds(size) / 3600.0
    return credits_per_hour(size) * hours + time_value * hours


def best_size(job: SimJob, time_value: float, max_size: int) -> int:
    return min(range(max_size + 1), key=lambda s: true_objective(job, s, time_value))


def simulate(
    *,
    n_jobs: int = 40,
    rounds: int = 30,
    seed: int = 7,
    time_value: float = 1.0,
    max_size: int = 5,
    follow_experiments: bool = True,
) -> dict:
    """Run the fleet for `rounds` cycles, acting on the advisor's output.

    Returns excess cost against an oracle that knows every curve, per round.
    Zero is perfect. With `follow_experiments=False` the fleet only ever takes
    confident recommendations — the shadow-mode case where nobody runs trials.
    """
    rng = random.Random(seed)
    fleet = make_fleet(n_jobs, rng, max_size)
    size = {job.key: job.start_size for job in fleet}
    oracle = {job.key: best_size(job, time_value, max_size) for job in fleet}
    log: list[Observation] = []
    excess: list[float] = []
    model = SizingModel(time_value)

    for _ in range(rounds):
        spent = sum(true_objective(job, size[job.key], time_value) for job in fleet)
        ideal = sum(true_objective(job, oracle[job.key], time_value) for job in fleet)
        excess.append(spent / ideal - 1.0)

        for job in fleet:
            log.append(job.run(size[job.key], rng))

        # Rebuilt from the full log each cycle, exactly as the real pass does.
        model = SizingModel(time_value)
        model.fit(log)
        for job in fleet:
            rec = model.recommend(job.key, max_size=max_size)
            if rec is None:
                continue
            if rec.kind == "CHANGE":
                size[job.key] = size_index(rec.recommended_size)
            elif rec.explore_size and follow_experiments:
                size[job.key] = size_index(rec.explore_size)

    within_one = sum(abs(size[j.key] - oracle[j.key]) <= 1 for j in fleet) / len(fleet)
    exact = sum(size[j.key] == oracle[j.key] for j in fleet) / len(fleet)
    return {
        "jobs": n_jobs,
        "rounds": rounds,
        "excess_cost_start": excess[0],
        "excess_cost_end": excess[-1],
        "excess_cost_by_round": excess,
        "share_on_best_size": exact,
        "share_within_one_size": within_one,
        "fleet_scaling_slope": model.shared.theta[0],
        "noise_sigma": model.noise.sigma,
        "sizes": [SIZES[s] for s in range(max_size + 1)],
    }
