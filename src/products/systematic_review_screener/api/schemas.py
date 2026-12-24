"""Request and response shapes."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

from foundation.api.text import no_null_bytes
from products.systematic_review_screener.application.library import Meaning
from products.systematic_review_screener.domain.opinion import Opinion
from products.systematic_review_screener.domain.ranking import Method
from products.systematic_review_screener.domain.reviews import Choice, Decision, Stage, WorkStatus

# The constraints come first: after another validator, a blank text would pass the minimum length.
Line = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000), AfterValidator(no_null_bytes)
]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, max_length=200), AfterValidator(no_null_bytes)]


class FromObject(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class ReviewIn(BaseModel):
    name: Line
    question: Line
    include: list[Line] = Field(min_length=1, max_length=30, description="Inclusion criteria")
    exclude: list[Line] = Field(default=[], max_length=30, description="Exclusion criteria")


class CriterionOut(FromObject):
    id: str
    kind: Literal["include", "exclude"]
    text: str


class ReviewInfoOut(FromObject):
    id: UUID
    name: str
    question: str
    records: int
    created_by: str
    created_at: datetime


class ReviewOut(ReviewInfoOut):
    criteria: list[CriterionOut]


class ImportOut(FromObject):
    id: UUID
    filename: str
    source: str
    status: WorkStatus
    error: str | None
    records: int
    duplicates: int
    skipped: int = Field(description="Records without a title, which were left out")
    shortened: int = Field(description="Records with a very long field that was cut")
    created_by: str
    created_at: datetime


class VoteOut(FromObject):
    reviewer: str
    decision: Choice
    reason: str


class SettledOut(FromObject):
    decision: Decision
    reason: str
    decided_by: str | None = Field(description="Null when the two votes agreed")
    votes: list[VoteOut]


class CardOut(FromObject):
    id: UUID
    number: int
    title: str
    abstract: str
    authors: str
    year: str
    doi: str
    source: str


class RecordOut(CardOut):
    duplicate_of: int | None = Field(description="Number of the record that is kept")
    original_title: str | None = Field(description="Title of the record that is kept")
    retrieved: bool | None = Field(description="Whether the full text was found")
    my_votes: dict[Stage, VoteOut]
    settled: dict[Stage, SettledOut] = Field(description="Decided stages. Votes of others appear only here")


class NextOut(FromObject):
    record: CardOut | None
    remaining: int = Field(description="Records left for you")
    order: Method = Field(description="How your queue is ordered")
    is_check: bool = Field(description="A recall check is running, and its random records come first")
    is_ordering: bool = Field(description="A better order is being made")


class VoteIn(BaseModel):
    stage: Stage
    decision: Choice = Field(description="maybe is for abstracts only and counts as include")
    reason: Reason = Field(default="", description="Required to exclude a full text")


class DecisionIn(BaseModel):
    stage: Stage
    decision: Decision
    reason: Reason = ""
    replaces: Decision | None = Field(default=None, description="To correct a decision, the one you see now")


class RetrievedIn(BaseModel):
    retrieved: bool | None


class OpinionOut(FromObject):
    status: WorkStatus
    opinion: Opinion | None
    error: str | None


class ConflictOut(CardOut):
    stage: Stage
    opinion: OpinionOut | None


class HitOut(FromObject):
    record: RecordOut
    matches_words: bool
    similarity: float | None = Field(description="Cosine similarity, for records found by meaning")


class SearchOut(FromObject):
    hits: list[HitOut]
    meaning: Meaning = Field(description="`pending`: only words were used. Ask again in a moment for more")
    not_indexed: int = Field(description="Records that can be found by words only, for now")


class PrismaOut(FromObject):
    identified: int
    by_source: dict[str, int]
    duplicates: int
    screened: int
    not_yet_screened: int
    excluded_abstract: int
    sought: int
    not_retrieved: int
    assessed: int
    awaiting_assessment: int
    excluded_fulltext: int
    exclusion_reasons: dict[str, int]
    included: int


class StageOut(FromObject):
    double_reviewed: int
    agreement: float | None
    kappa: float | None


class EstimateOut(FromObject):
    found: int
    population: int
    sample: int
    sample_relevant: int
    missed_estimate: float
    missed_high: int
    recall: float | None
    recall_low: float | None = Field(description="One-sided lower confidence bound")
    confidence: float


class CheckIn(BaseModel):
    size: int = Field(ge=1, le=20_000, description="Number of random records to screen")


class CheckOut(BaseModel):
    created_at: datetime
    sample: int
    done: int
    estimate: EstimateOut | None = Field(description="Once every record of the sample is decided")


class ProgressOut(BaseModel):
    prisma: PrismaOut
    stages: dict[Stage, StageOut] = Field(description="Decided records only")
    conflicts_for_me: int = Field(description="Conflicts that you can decide, because you did not vote on them")
    check: CheckOut | None
    suggested_check: int | None = Field(description="Size that could show 95% recall if nothing relevant turns up")
