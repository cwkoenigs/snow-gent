"""A linear reward model with honest uncertainty, written out by hand.

This is the learning core: Bayesian ridge regression, updated one observation
at a time, with the predictive uncertainty that makes it a *bandit* rather than
a curve fit. It is the model inside LinUCB.

Why uncertainty is the whole point. A plain regression says "Large would take
40 seconds". This says "Large would take 40 seconds, and I have never seen this
job on anything but Medium, so I could be off by a factor of two". The second
statement is what lets the caller tell a recommendation it can stand behind
from an experiment worth running — and a system that cannot tell those apart
either never tries anything new or confidently recommends things it has no
evidence for.

No numpy. The matrices here are 2x2 to 5x5, the agent image deliberately ships
with two dependencies, and every operation is short enough to read.

The maths, for a feature vector x and an observed outcome y:

    A     = prior + sum(x xT)        precision: how much has been seen, and where
    b     = sum(x * y)
    theta = A^-1 b                   the fitted weights
    mean  = theta . x                the prediction
    width = sqrt(xT A^-1 x)          how unfamiliar x is, in units of noise

`A^-1` is maintained directly with the Sherman-Morrison identity, so an update
is O(d^2) and nothing is ever inverted.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

Vector = list[float]
Matrix = list[list[float]]


def _dot(a: Vector, b: Vector) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


def _matvec(m: Matrix, v: Vector) -> Vector:
    return [_dot(row, v) for row in m]


@dataclass
class LinearModel:
    """Online Bayesian ridge regression over a fixed-length feature vector.

    `prior_precision` sets, per feature, how firmly the weight is held at zero
    before any data arrives. Small means "I have no idea, let the data decide";
    large means "assume no effect unless shown otherwise". It is per-feature
    because those are different claims for different features — see `sizing.py`.
    """

    prior_precision: Vector
    a_inv: Matrix = field(default_factory=list)
    b: Vector = field(default_factory=list)
    n: int = 0

    def __post_init__(self) -> None:
        if any(p <= 0 or not math.isfinite(p) for p in self.prior_precision):
            # Zero precision is an infinite prior variance: A is singular and
            # the first prediction divides by nothing.
            raise ValueError("every prior precision must be a positive, finite number")
        d = len(self.prior_precision)
        if not self.a_inv:
            self.a_inv = [
                [1.0 / self.prior_precision[i] if i == j else 0.0 for j in range(d)]
                for i in range(d)
            ]
        if not self.b:
            self.b = [0.0] * d

    @property
    def dim(self) -> int:
        return len(self.prior_precision)

    @property
    def theta(self) -> Vector:
        return _matvec(self.a_inv, self.b)

    def predict(self, x: Vector) -> float:
        return _dot(self.theta, x)

    def width(self, x: Vector) -> float:
        """Predictive standard deviation at x, in units of the noise level.

        Large where the model has seen little like x, small where it has seen
        plenty. Shrinks only along directions that were actually observed:
        a hundred runs at one size say nothing about the slope across sizes.
        """
        return math.sqrt(max(_dot(x, _matvec(self.a_inv, x)), 0.0))

    def update(self, x: Vector, y: float) -> None:
        """Fold in one observation.

        Sherman-Morrison:  (A + x xT)^-1 = A^-1 - (A^-1 x)(A^-1 x)T / (1 + xT A^-1 x)
        """
        if len(x) != self.dim:
            raise ValueError(f"expected {self.dim} features, got {len(x)}")
        if not math.isfinite(y) or not all(math.isfinite(v) for v in x):
            # One NaN would spread through A^-1 and poison every later
            # prediction, with nothing downstream able to tell.
            raise ValueError("observations must be finite")

        ax = _matvec(self.a_inv, x)
        denom = 1.0 + _dot(x, ax)
        for i in range(self.dim):
            row = self.a_inv[i]
            scale = ax[i] / denom
            for j in range(self.dim):
                row[j] -= scale * ax[j]
        for i in range(self.dim):
            self.b[i] += x[i] * y
        self.n += 1


@dataclass
class NoiseEstimate:
    """Running estimate of how far outcomes land from predictions.

    Fed with *prequential* errors — each prediction is scored before the model
    is updated with its outcome. Scoring after the update would measure how
    well the model memorised the point, and the uncertainty would come out
    flattering exactly when there is least data.
    """

    floor: float = 0.05
    initial: float = 0.5
    sum_sq: float = 0.0
    n: int = 0

    def observe(self, error: float) -> None:
        if math.isfinite(error):
            self.sum_sq += error * error
            self.n += 1

    @property
    def sigma(self) -> float:
        if self.n < 5:
            # Too few errors to trust. Stay wide: an overconfident learner on
            # its first handful of runs is the failure mode worth avoiding.
            return self.initial
        return max(math.sqrt(self.sum_sq / self.n), self.floor)
