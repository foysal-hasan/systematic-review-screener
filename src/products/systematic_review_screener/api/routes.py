"""HTTP routes. Reviews are shared by the organization. Votes are not: see `application/screening.py`."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile

from foundation.api.dependencies import PrincipalDep
from products.systematic_review_screener.application.library import Library
from products.systematic_review_screener.application.ports import RecordFilter, Viewer
from products.systematic_review_screener.application.queue import Queue
from products.systematic_review_screener.application.reporting import CheckStatus, Reporting
from products.systematic_review_screener.application.screening import OpenConflict, Screening

from .schemas import (
    CardOut,
    CheckIn,
    CheckOut,
    ConflictOut,
    DecisionIn,
    EstimateOut,
    ImportOut,
    Line,
    NextOut,
    OpinionOut,
    PrismaOut,
    ProgressOut,
    RecordOut,
    RetrievedIn,
    ReviewIn,
    ReviewInfoOut,
    ReviewOut,
    SearchOut,
    StageOut,
    VoteIn,
)

Limit = Annotated[int, Query(ge=1, le=100)]
Before = Annotated[UUID | None, Query(description="Return items older than this id")]
After = Annotated[UUID | None, Query(description="Return records after this id")]


@dataclass(frozen=True)
class Example:
    review: ReviewIn
    files: Sequence[tuple[str, bytes]]


def get_viewer(who: PrincipalDep) -> Viewer:
    return Viewer(who.org_id, who.user_id, who.actor)


def get_reviewer(who: PrincipalDep) -> Viewer:
    """Blind screening needs to know the person, so API keys are refused."""
    return Viewer(who.org_id, who.require_person(), who.actor)


ViewerDep = Annotated[Viewer, Depends(get_viewer)]
ReviewerDep = Annotated[Viewer, Depends(get_reviewer)]


def build_router(
    library: Library, queue: Queue, screening: Screening, reporting: Reporting, example: Example
) -> APIRouter:
    router = APIRouter(tags=["Systematic review screener"])

    @router.post("/reviews", status_code=201)
    async def create_review(body: ReviewIn, viewer: ViewerDep) -> ReviewOut:
        """A review question with its criteria. They cannot be changed later."""
        review = await library.create(viewer, body.name, body.question, body.include, body.exclude)
        return ReviewOut.model_validate(review)

    @router.post("/reviews/example", status_code=201)
    async def create_example(viewer: ViewerDep) -> ReviewOut:
        """An invented review with 70 invented records from two databases."""
        body = example.review
        review = await library.create(viewer, body.name, body.question, body.include, body.exclude)
        for name, content in example.files:
            await library.add_file(viewer, review.id, name, name.rsplit(".", 1)[0], content)
        return ReviewOut.model_validate(review)

    @router.get("/reviews")
    async def list_reviews(viewer: ViewerDep, before: Before = None, limit: Limit = 50) -> list[ReviewInfoOut]:
        """Newest first, with the number of records in each."""
        return [ReviewInfoOut.model_validate(r) for r in await library.page(viewer, before, limit)]

    @router.get("/reviews/{review_id}")
    async def get_review(review_id: UUID, viewer: ViewerDep) -> ReviewOut:
        """A review with its criteria. `I` marks inclusion and `E` exclusion."""
        return ReviewOut.model_validate(await library.get(viewer, review_id))

    @router.delete("/reviews/{review_id}", status_code=204)
    async def delete_review(review_id: UUID, viewer: ViewerDep) -> None:
        """Also deletes its records and votes."""
        await library.delete(viewer, review_id)

    @router.post("/reviews/{review_id}/imports", status_code=202)
    async def add_import(
        review_id: UUID,
        file: Annotated[UploadFile, File(description="A .ris, .nbib or .csv export, up to 5 MB")],
        source: Annotated[Line, Form(description="Database name shown in the PRISMA counts")],
        viewer: ViewerDep,
    ) -> list[ImportOut]:
        """Reads the file in the background and marks duplicates. Read the imports until none is `working`."""
        await library.add_file(viewer, review_id, (file.filename or "")[-200:], source, await file.read())
        return [ImportOut.model_validate(i) for i in await library.imports(viewer, review_id, None, 50)]

    @router.get("/reviews/{review_id}/imports")
    async def list_imports(
        review_id: UUID, viewer: ViewerDep, before: Before = None, limit: Limit = 50
    ) -> list[ImportOut]:
        """Newest first, with counts of records, duplicates and skipped rows."""
        return [ImportOut.model_validate(i) for i in await library.imports(viewer, review_id, before, limit)]

    @router.get("/reviews/{review_id}/records")
    async def list_records(
        review_id: UUID, viewer: ViewerDep, show: RecordFilter = RecordFilter.ALL, after: After = None,
        limit: Limit = 50,
    ) -> list[RecordOut]:
        """In import order, with your own votes. Votes of others appear once a stage is decided."""
        return [RecordOut.model_validate(r) for r in await library.records(viewer, review_id, show, after, limit)]

    @router.get("/reviews/{review_id}/search")
    async def search(
        review_id: UUID, q: Annotated[Line, Query(max_length=500)], viewer: ViewerDep, limit: Limit = 20
    ) -> SearchOut:
        """Finds records by words and by meaning."""
        return SearchOut.model_validate(await library.search(viewer, review_id, q, limit))

    @router.get("/reviews/{review_id}/records/{record_id}")
    async def get_record(review_id: UUID, record_id: UUID, viewer: ViewerDep) -> RecordOut:
        """One record, with your own votes. Votes of others appear once a stage is decided."""
        return RecordOut.model_validate(await library.record(viewer, review_id, record_id))

    @router.delete("/reviews/{review_id}/records/{record_id}/duplicate")
    async def not_duplicate(review_id: UUID, record_id: UUID, viewer: ViewerDep) -> RecordOut:
        """Say that a record is not a duplicate after all, so that it gets screened."""
        return RecordOut.model_validate(await library.not_duplicate(viewer, review_id, record_id))

    @router.get("/reviews/{review_id}/next")
    async def next_record(review_id: UUID, viewer: ReviewerDep) -> NextOut:
        """The next abstract for you."""
        return NextOut.model_validate(await queue.next(viewer, review_id))

    @router.post("/reviews/{review_id}/records/{record_id}/vote")
    async def vote(review_id: UUID, record_id: UUID, body: VoteIn, viewer: ReviewerDep) -> RecordOut:
        """Two equal votes decide a record. You can change your vote until then. The reply never says whether
        somebody else has voted, unless your vote decided the record."""
        record = await screening.vote(viewer, review_id, record_id, body.stage, body.decision, body.reason)
        return RecordOut.model_validate(record)

    @router.get("/reviews/{review_id}/conflicts")
    async def list_conflicts(
        review_id: UUID, viewer: ReviewerDep, after: After = None, limit: Limit = 50
    ) -> list[ConflictOut]:
        """Records on which two other people disagree. You are not told how they voted before you decide."""
        return [_conflict(c) for c in await screening.conflicts(viewer, review_id, after, limit)]

    @router.post("/reviews/{review_id}/records/{record_id}/opinion", status_code=202)
    async def ask_opinion(review_id: UUID, record_id: UUID, viewer: ReviewerDep) -> OpinionOut:
        """Asks the AI about an abstract conflict that you can decide. It never decides anything. Read the conflicts
        until its status is no longer `working`."""
        return OpinionOut.model_validate(await screening.ask_opinion(viewer, review_id, record_id))

    @router.post("/reviews/{review_id}/records/{record_id}/decision")
    async def decide(review_id: UUID, record_id: UUID, body: DecisionIn, viewer: ReviewerDep) -> RecordOut:
        """Decide a conflict between two other people, or correct a decision."""
        record = await screening.decide(
            viewer, review_id, record_id, body.stage, body.decision, body.reason, body.replaces
        )
        return RecordOut.model_validate(record)

    @router.get("/reviews/{review_id}/fulltexts")
    async def list_fulltexts(
        review_id: UUID, viewer: ViewerDep, after: After = None, limit: Limit = 50
    ) -> list[RecordOut]:
        """Records that passed abstract screening."""
        return [RecordOut.model_validate(r) for r in await screening.fulltexts(viewer, review_id, after, limit)]

    @router.put("/reviews/{review_id}/records/{record_id}/retrieved")
    async def set_retrieved(review_id: UUID, record_id: UUID, body: RetrievedIn, viewer: ViewerDep) -> RecordOut:
        """Says whether the full text was found. `false` counts as not retrieved in the PRISMA diagram."""
        return RecordOut.model_validate(await screening.set_retrieved(viewer, review_id, record_id, body.retrieved))

    @router.get("/reviews/{review_id}/progress")
    async def get_progress(review_id: UUID, viewer: ViewerDep) -> ProgressOut:
        """Counts decided records only, so that no number reveals a vote."""
        p = await reporting.progress(viewer, review_id)
        return ProgressOut(
            prisma=PrismaOut.model_validate(p.prisma),
            stages={stage: StageOut.model_validate(s) for stage, s in p.stages.items()},
            conflicts_for_me=p.conflicts_for_me, check=_check(p.check) if p.check else None,
            suggested_check=p.suggested_check,
        )

    @router.post("/reviews/{review_id}/check", status_code=201)
    async def start_check(review_id: UUID, body: CheckIn, viewer: ViewerDep) -> CheckOut:
        """Draws a random sample of undecided records to estimate recall. It comes first in every queue."""
        return _check(await reporting.start_check(viewer, review_id, body.size))

    @router.get("/reviews/{review_id}/export.csv", response_class=Response)
    async def export(review_id: UUID, viewer: ViewerDep) -> Response:
        """Every record. Decisions and votes appear once a record is decided."""
        disposition = {"content-disposition": 'attachment; filename="review.csv"'}
        return Response(
            await reporting.export_csv(viewer, review_id), media_type="text/csv; charset=utf-8", headers=disposition
        )

    return router


def _conflict(found: OpenConflict) -> ConflictOut:
    return ConflictOut(
        **CardOut.model_validate(found.conflict).model_dump(), stage=found.conflict.stage,
        opinion=OpinionOut.model_validate(found.opinion) if found.opinion else None,
    )


def _check(status: CheckStatus) -> CheckOut:
    return CheckOut(
        created_at=status.check.created_at, sample=len(status.check.sample), done=status.check.done,
        estimate=EstimateOut.model_validate(status.estimate) if status.estimate else None,
    )
