"""Interfaces the use cases need. A unit of work belongs to one viewer: what it returns about votes is limited to
their own votes and decided records."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol
from uuid import UUID

from foundation.application.ports import JobQueue
from foundation.domain.files import Cell
from products.systematic_review_screener.domain.duplicates import Known
from products.systematic_review_screener.domain.opinion import Opinion
from products.systematic_review_screener.domain.outcomes import Group
from products.systematic_review_screener.domain.parsing import NewRecord, Parsed
from products.systematic_review_screener.domain.ranking import Material, Method, Ranking
from products.systematic_review_screener.domain.reviews import (
    Card,
    Choice,
    Criterion,
    Decision,
    Import,
    RecordState,
    RecordView,
    Review,
    ReviewInfo,
    Stage,
    Vote,
    WorkStatus,
)


@dataclass(frozen=True)
class Viewer:
    org_id: UUID
    user_id: UUID | None  # None for API keys and jobs, which have no votes and see only decided records
    name: str = ""


class RecordFilter(StrEnum):
    ALL = "all"
    UNDECIDED = "undecided"
    INCLUDED = "included"  # passed the abstract stage
    EXCLUDED = "excluded"
    DUPLICATES = "duplicates"


@dataclass(frozen=True)
class OpinionState:
    id: UUID
    record_id: UUID
    status: WorkStatus
    opinion: Opinion | None
    error: str | None


@dataclass(frozen=True)
class Conflict(Card):
    """Says only that two reviewers disagree, not who voted what."""

    stage: Stage


@dataclass(frozen=True)
class Check:
    created_at: datetime
    population: int
    sample: Sequence[int]
    done: int
    sample_relevant: int
    found_before: int  # relevant among the records that were decided when the sample was drawn

    @property
    def is_running(self) -> bool:
        return self.done < len(self.sample)


@dataclass(frozen=True)
class Document:
    number: int
    title: str
    abstract: str


class ReviewStore(Protocol):
    async def plan(self) -> str: ...
    async def lock(self) -> None:
        """Serialize additions, which are checked against the plan's limit and get the next numbers."""

    async def count_records(self) -> int:
        """All records of the organization."""

    async def add_review(self, name: str, question: str, criteria: Sequence[Criterion], actor: str) -> UUID: ...
    async def review(self, review_id: UUID) -> Review | None: ...
    async def lock_review(self, review_id: UUID) -> None: ...
    async def reviews(self, before: UUID | None, limit: int) -> list[ReviewInfo]: ...
    async def delete_review(self, review_id: UUID) -> bool: ...

    async def add_import(self, review_id: UUID, filename: str, source: str, content: bytes, actor: str) -> UUID: ...
    async def import_content(self, import_id: UUID) -> tuple[Import, UUID, bytes] | None:
        """The import, its review and the file, if it was not read yet."""

    async def imports(self, review_id: UUID, before: UUID | None, limit: int) -> list[Import]: ...
    async def known(self, review_id: UUID) -> tuple[list[Known], int]:
        """Records that are not duplicates, and the highest number in use."""

    async def add_records(
        self, review_id: UUID, source: str, records: Mapping[int, NewRecord], duplicates: Mapping[int, int]
    ) -> None: ...
    async def finish_import(self, import_id: UUID, parsed: Parsed, duplicates: int) -> bool:
        """Only once."""

    async def fail_import(self, import_id: UUID, error: str) -> None:
        """Only if it was not read yet."""

    async def records(
        self, review_id: UUID, show: RecordFilter, after: UUID | None, limit: int
    ) -> list[RecordView]: ...
    async def record(self, review_id: UUID, record_id: UUID) -> RecordView | None: ...
    async def not_duplicate(self, review_id: UUID, record_id: UUID) -> bool: ...
    async def set_retrieved(self, record_id: UUID, retrieved: bool | None) -> None: ...

    async def lock_record(self, review_id: UUID, record_id: UUID) -> RecordState | None: ...
    async def save_vote(self, record_id: UUID, stage: Stage, choice: Choice, reason: str) -> list[Vote]:
        """Save the viewer's vote and return all votes of the stage, for the rules only."""

    async def settle(
        self, record_id: UUID, stage: Stage, decision: Decision, reason: str, decided_by: str | None
    ) -> None: ...

    async def open_abstracts(self, review_id: UUID) -> list[int]:
        """Numbers of the records that the viewer can still vote on for the first time."""

    async def order(self, review_id: UUID) -> list[int]:
        """The viewer's own order, best first. Records can be missing."""

    async def card(self, review_id: UUID, number: int) -> Card | None: ...

    async def fulltexts(self, review_id: UUID, after: UUID | None, limit: int) -> list[RecordView]: ...
    async def conflicts(self, review_id: UUID, after: UUID | None, limit: int) -> list[Conflict]:
        """Conflicts that the viewer may decide: those they did not vote on."""

    async def count_conflicts(self, review_id: UUID) -> int:
        """Counted like `conflicts`, so the number says nothing about records the viewer voted on."""

    async def start_opinion(self, record_id: UUID, actor: str) -> UUID | None:
        """Return the id of the new opinion, or None if there is one already or it is being written."""

    async def opinion_task(self, opinion_id: UUID) -> tuple[UUID, Card] | None:
        """The review and the record, while this opinion is being written."""

    async def opinions(self, record_ids: Sequence[UUID]) -> list[OpinionState]: ...
    async def save_opinion(self, opinion_id: UUID, opinion: Opinion | None, error: str | None) -> None: ...
    async def drop_opinion(self, record_id: UUID) -> None: ...

    async def material(self, review_id: UUID) -> Material:
        """Labels are decided records and the viewer's own votes."""

    async def ranking(self, review_id: UUID) -> Ranking | None: ...
    async def start_ranking(self, review_id: UUID, material: Material) -> int | None:
        """Return the new run number, or None if an order is being made already."""

    async def documents(self, review_id: UUID) -> list[Document]: ...
    async def labels(self, review_id: UUID) -> dict[int, bool]: ...
    async def nearest(self, review_id: UUID, vector: list[float]) -> list[int]: ...
    async def save_ranking(self, review_id: UUID, run: int, method: Method, numbers: Sequence[int] | None) -> None:
        """None if it failed. Only if this run is still the current one."""

    async def without_embedding(self, review_id: UUID, limit: int) -> dict[UUID, str]: ...
    async def save_embeddings(self, vectors: Mapping[UUID, list[float]]) -> None: ...
    async def query_vector(self, text: str) -> list[float] | None: ...
    async def want_query_vector(self, text: str) -> bool:
        """False if somebody else asked for it a moment ago."""

    async def save_query_vector(self, text: str, vector: list[float]) -> None: ...
    async def matching_words(self, review_id: UUID, text: str, limit: int) -> list[UUID]: ...
    async def similar(self, review_id: UUID, vector: list[float], limit: int) -> dict[UUID, float]: ...
    async def views(self, record_ids: Sequence[UUID]) -> dict[UUID, RecordView]: ...

    async def groups(self, review_id: UUID) -> list[Group]: ...
    async def vote_pairs(self, review_id: UUID, stage: Stage) -> dict[tuple[bool, bool], int]:
        """Of decided records only."""

    async def add_check(self, review_id: UUID, population: int, sample: Sequence[int], decided: Sequence[int]) -> None:
        ...
    async def check(self, review_id: UUID) -> Check | None:
        """The latest."""

    async def by_decision(self, review_id: UUID) -> tuple[list[int], list[int]]:
        """Numbers of the records without and with an abstract decision."""

    async def export(self, review_id: UUID) -> list[list[Cell]]: ...


class ReviewUnit(Protocol):
    @property
    def store(self) -> ReviewStore: ...
    @property
    def jobs(self) -> JobQueue: ...


class ReviewUnits(Protocol):
    def __call__(self, viewer: Viewer) -> AbstractAsyncContextManager[ReviewUnit]: ...


@dataclass(frozen=True)
class Order:
    """Positions of documents, best first."""

    learned: list[int] | None
    words: list[int]


class Ranker(Protocol):
    async def rank(self, documents: Sequence[str], labels: Mapping[int, bool], question: str) -> Order | None:
        """None if it needs too much time or memory. Labels are by position."""
