"""Orders the queue. An order never excludes a record."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

from .reviews import Criterion, Review, WorkStatus

RETRAIN_AFTER = 5  # new decisions
EAGER_UNTIL = 20  # With few decisions, each one changes the order a lot.


class Method(StrEnum):
    LEARNED = "learned from your votes and the decisions so far"
    WORDS_AND_MEANING = "similar words and meaning to the review question"
    WORDS = "similar words to the review question"
    IMPORT = "import order"


@dataclass(frozen=True)
class Material:
    """What an order is made from. It changes when records or decisions are added."""

    records: int
    embedded: int
    labels: int


@dataclass(frozen=True)
class Ranking:
    status: WorkStatus
    made_from: Material
    method: Method

    def is_stale(self, now: Material) -> bool:
        old = self.made_from
        embedding_is_done = now.embedded == now.records and old.embedded < now.embedded
        step = 1 if old.labels < EAGER_UNTIL else RETRAIN_AFTER
        return old.records != now.records or embedding_is_done or abs(now.labels - old.labels) >= step


def fuse[T: (int, UUID)](*rankings: Sequence[T]) -> list[T]:
    """Reciprocal rank fusion: items near the top of either list come first."""
    scores: dict[T, float] = defaultdict(float)
    for ranking in rankings:
        for position, item in enumerate(ranking):
            scores[item] += 1 / (60 + position)
    return sorted(scores, key=lambda item: (-scores[item], item))


def first_in_order(waiting: Sequence[int], sample: Collection[int], order: Sequence[int]) -> int | None:
    """Records of a check come first, then the best in the order, then the rest as they were imported."""
    wanted = set(waiting)
    candidates = wanted.intersection(sample) or wanted
    return next((n for n in order if n in candidates), min(candidates, default=None))


def question_text(review: Review) -> str:
    wanted: list[Criterion] = [c for c in review.criteria if c.kind == "include"]
    return " ".join([review.question, *(c.text for c in wanted)])
