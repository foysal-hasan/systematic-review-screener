"""Reviews, records and votes, and what one person may see of them."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Literal
from uuid import UUID

VOTES_NEEDED = 2


class Stage(StrEnum):
    ABSTRACT = "abstract"
    FULLTEXT = "fulltext"


class Choice(StrEnum):
    INCLUDE = "include"
    MAYBE = "maybe"  # for abstracts only
    EXCLUDE = "exclude"


class Decision(StrEnum):
    INCLUDE = "include"
    EXCLUDE = "exclude"


class WorkStatus(StrEnum):
    WORKING = "working"
    READY = "ready"
    FAILED = "failed"


@dataclass(frozen=True)
class Criterion:
    id: str
    kind: Literal["include", "exclude"]
    text: str


@dataclass(frozen=True)
class ReviewInfo:
    id: UUID
    name: str
    question: str
    records: int
    created_by: str
    created_at: datetime


@dataclass(frozen=True)
class Review(ReviewInfo):
    criteria: Sequence[Criterion]


@dataclass(frozen=True)
class Import:
    id: UUID
    filename: str
    source: str
    status: WorkStatus
    error: str | None
    records: int
    duplicates: int
    skipped: int  # records without a title
    shortened: int  # records with a very long field
    created_by: str
    created_at: datetime


@dataclass(frozen=True)
class Vote:
    reviewer: str
    decision: Choice
    reason: str


@dataclass(frozen=True)
class Settled:
    """The decision of a stage. Votes are in it because they may be seen from now on."""

    decision: Decision
    reason: str
    decided_by: str | None  # None when the two votes agreed
    votes: Sequence[Vote]


@dataclass(frozen=True)
class Card:
    """What a reviewer reads."""

    id: UUID
    number: int
    title: str
    abstract: str
    authors: str
    year: str
    doi: str
    source: str


@dataclass(frozen=True)
class RecordView(Card):
    """A record as one person may see it: their own votes, and everybody's once a stage is decided."""

    duplicate_of: int | None
    original_title: str | None
    retrieved: bool | None
    my_votes: dict[Stage, Vote]
    settled: dict[Stage, Settled]


@dataclass(frozen=True)
class RecordState:
    """For the rules only. It says more than a reviewer may know, so it never leaves the use cases."""

    id: UUID
    is_duplicate: bool
    retrieved: bool | None
    decisions: dict[Stage, Decision | None]
    votes: dict[Stage, int]
    has_my_vote: dict[Stage, bool]

    def in_conflict(self, stage: Stage) -> bool:
        return self.votes[stage] >= VOTES_NEEDED and self.decisions[stage] is None


def number_criteria(include: Sequence[str], exclude: Sequence[str]) -> list[Criterion]:
    return [Criterion(f"I{n}", "include", t) for n, t in enumerate(include, 1)] + [
        Criterion(f"E{n}", "exclude", t) for n, t in enumerate(exclude, 1)
    ]
