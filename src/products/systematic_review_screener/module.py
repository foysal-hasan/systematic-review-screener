"""Connects the parts of the systematic review screener and hands them to the service."""

from __future__ import annotations

from pathlib import Path
from uuid import UUID

from foundation.infrastructure.jobs import Job
from foundation.services import ProductModule, Services

from .api.routes import Example, build_router
from .api.schemas import ReviewIn
from .application.library import EMBED_JOB, IMPORT_JOB, QUERY_JOB, Library
from .application.ports import Viewer
from .application.queue import RANK_JOB, Queue
from .application.reporting import Reporting
from .application.screening import OPINION_JOB, PRODUCT, Screening
from .infrastructure.ranker import ChildProcessRanker
from .infrastructure.store import PostgresReviewUnits

DATA = Path(__file__).parent / "data"


def load_example() -> Example:
    review = ReviewIn.model_validate_json((DATA / "example_protocol.json").read_bytes())
    names = ("example_database_a.ris", "example_database_b.csv")
    return Example(review, [(name, (DATA / name).read_bytes()) for name in names])


def create(services: Services) -> ProductModule:
    units = PostgresReviewUnits(services.database)
    library, queue = Library(units, services.embedder), Queue(units, services.embedder, ChildProcessRanker())
    screening = Screening(units, services.model)

    async def read_import(job: Job) -> None:
        await library.read_import(_org(job), UUID(job.payload["import_id"]))

    async def import_failed(job: Job) -> None:
        await library.give_up_import(_org(job), UUID(job.payload["import_id"]))

    async def embed(job: Job) -> None:
        await library.embed(_org(job), UUID(job.payload["review_id"]))

    async def embed_query(job: Job) -> None:
        await library.embed_query(_org(job), job.payload["text"])

    async def rank(job: Job) -> None:
        await queue.rank(*_ranking(job))

    async def rank_failed(job: Job) -> None:
        await queue.give_up(*_ranking(job))

    async def opinion(job: Job) -> None:
        await screening.write_opinion(_org(job), UUID(job.payload["opinion_id"]))

    async def opinion_failed(job: Job) -> None:
        await screening.give_up_opinion(_org(job), UUID(job.payload["opinion_id"]))

    return ProductModule(
        slug=PRODUCT,
        name="Systematic review screener",
        summary="Screen thousands of abstracts with two blind reviewers, the likely relevant ones first.",
        router=build_router(library, queue, screening, Reporting(units), load_example()),
        jobs={
            IMPORT_JOB: read_import, EMBED_JOB: embed, QUERY_JOB: embed_query, RANK_JOB: rank, OPINION_JOB: opinion,
        },
        failed_jobs={IMPORT_JOB: import_failed, RANK_JOB: rank_failed, OPINION_JOB: opinion_failed},
    )


def _org(job: Job) -> UUID:
    if job.org_id is None:
        raise ValueError(f"{job.kind} needs an organization")
    return job.org_id


def _ranking(job: Job) -> tuple[Viewer, UUID, int]:
    viewer = Viewer(_org(job), UUID(job.payload["user_id"]))
    return viewer, UUID(job.payload["review_id"]), job.payload["run"]
