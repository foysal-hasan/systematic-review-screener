"""Estimates recall from a random check of records that have not been screened (an elusion test)."""

from __future__ import annotations

from dataclasses import dataclass
from math import exp, lgamma

CONFIDENCE = 0.95
TARGET = 0.95


@dataclass(frozen=True)
class Estimate:
    found: int
    population: int
    sample: int
    sample_relevant: int
    missed_estimate: float
    missed_high: int
    recall: float | None
    recall_low: float | None  # one-sided lower confidence bound
    confidence: float


def _log_choose(n: int, k: int) -> float:
    return lgamma(n + 1) - lgamma(k + 1) - lgamma(n - k + 1)


def chance_of_at_most(k: int, population: int, relevant: int, sample: int) -> float:
    """P(X <= k) when `sample` records are drawn without replacement."""
    low, high = max(0, sample - (population - relevant)), min(k, relevant, sample)
    bottom = _log_choose(population, sample)
    return min(1.0, sum(
        exp(_log_choose(relevant, x) + _log_choose(population - relevant, sample - x) - bottom)
        for x in range(low, high + 1)
    ))


def upper_bound(k: int, population: int, sample: int, confidence: float = CONFIDENCE) -> int:
    """Largest number of relevant records in the population that is still plausible after seeing k."""
    if not 0 <= k <= sample <= population:
        raise ValueError("Need 0 <= k <= sample <= population.")
    low, high = k, population - (sample - k)
    while low < high:
        middle = (low + high + 1) // 2
        if chance_of_at_most(k, population, middle, sample) > 1 - confidence:
            low = middle
        else:
            high = middle - 1
    return low


def estimate(found: int, population: int, sample: int, k: int, confidence: float = CONFIDENCE) -> Estimate:
    """`found` relevant records were found outside the population; the sample from it contained k."""
    worst = upper_bound(k, population, sample, confidence)
    expected = k * population / sample
    now = found + k
    return Estimate(
        found=now, population=population, sample=sample, sample_relevant=k,
        missed_estimate=expected - k, missed_high=worst - k,
        recall=now / (found + expected) if found + expected else None,
        recall_low=now / (found + worst) if found + worst else None, confidence=confidence,
    )


def sample_size(found: int, population: int, target: float = TARGET, confidence: float = CONFIDENCE) -> int | None:
    """Smallest check that could show recall of at least `target` if it finds nothing relevant."""
    if not found or not population:
        return None
    low, high = 1, population
    while low < high:
        middle = (low + high) // 2
        if found / (found + upper_bound(0, population, middle, confidence)) >= target:
            high = middle
        else:
            low = middle + 1
    return low
