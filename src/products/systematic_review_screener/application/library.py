"""Reviews and their records: importing, duplicates, embeddings and search."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

from foundation.application.ports import Embedder
from foundation.domain.errors import Conflict, InvalidInput, LimitReached, NotFound
from foundation.domain.plans import PLANS
from products.systematic_review_screener.domain.duplicates import Known, find_duplicates
from products.systematic_review_screener.domain.parsing import parse
from products.systematic_review_screener.domain.ranking import fuse
from products.systematic_review_screener.domain.reviews import (
    Import,
    RecordView,
    Review,
    ReviewInfo,
    number_criteria,
)

from .ports import RecordFilter, ReviewStore, ReviewUnits, Viewer

IMPORT_JOB = "systematic_review_screener.import"
EMBED_JOB = "systematic_review_screener.embed"
QUERY_JOB = "systematic_review_screener.query"
EMBED_AT_ONCE = 64
BATCHES_PER_JOB = 8
EMBEDDED_CHARS = 4_000
SEARCH_POOL = 100
NO_REVIEW = "There is no such review."
NO_RECORD = "There is no such record in this review."


class Meaning(StrEnum):
    USED = "used"
    PENDING = "pending"  # A job is reading the search text. Ask again in a moment.


@dataclass(frozen=True)
class Hit:
    record: RecordView
    matches_words: bool
    similarity: float | None


@dataclass(frozen=True)
class Found:
    hits: Sequence[Hit]
    meaning: Meaning
    not_indexed: int  # records that can be found by words only, for now


async def existing_review(store: ReviewStore, review_id: UUID) -> Review:
    review = await store.review(review_id)
    if review is None:
        raise NotFound(NO_REVIEW)
    return review


async def existing_record(store: ReviewStore, review_id: UUID, record_id: UUID) -> RecordView:
    record = await store.record(review_id, record_id)
    if record is None:
        raise NotFound(NO_RECORD)
    return record


class Library:
    def __init__(self, units: ReviewUnits, embedder: Embedder):
        self._units, self._embedder = units, embedder

    async def create(
        self, viewer: Viewer, name: str, question: str, include: Sequence[str], exclude: Sequence[str]
    ) -> Review:
        async with self._units(viewer) as unit:
            criteria = number_criteria(include, exclude)
            review_id = await unit.store.add_review(name, question, criteria, viewer.name)
            return await existing_review(unit.store, review_id)

    async def get(self, viewer: Viewer, review_id: UUID) -> Review:
        async with self._units(viewer) as unit:
            return await existing_review(unit.store, review_id)

    async def page(self, viewer: Viewer, before: UUID | None, limit: int) -> list[ReviewInfo]:
        async with self._units(viewer) as unit:
            return await unit.store.reviews(before, limit)

    async def delete(self, viewer: Viewer, review_id: UUID) -> None:
        async with self._units(viewer) as unit:
            if not await unit.store.delete_review(review_id):
                raise NotFound(NO_REVIEW)

    # Imports
    async def add_file(self, viewer: Viewer, review_id: UUID, filename: str, source: str, content: bytes) -> None:
        if not filename.lower().endswith((".ris", ".nbib", ".csv", ".txt")):
            raise InvalidInput("Use a .ris, .nbib or .csv file.")
        async with self._units(viewer) as unit:
            await existing_review(unit.store, review_id)
            await _check_room(unit.store, 1)
            import_id = await unit.store.add_import(review_id, filename, source, content, viewer.name)
            await unit.jobs.add(IMPORT_JOB, {"import_id": str(import_id)}, viewer.org_id)

    async def imports(self, viewer: Viewer, review_id: UUID, before: UUID | None, limit: int) -> list[Import]:
        async with self._units(viewer) as unit:
            await existing_review(unit.store, review_id)
            return await unit.store.imports(review_id, before, limit)

    async def read_import(self, org_id: UUID, import_id: UUID) -> None:
        async with self._units(Viewer(org_id, None)) as unit:
            task = await unit.store.import_content(import_id)
        if task is None:
            return
        file, review_id, content = task
        try:
            parsed = await asyncio.to_thread(parse, file.filename, content)
            async with self._units(Viewer(org_id, None)) as unit:
                await _check_room(unit.store, len(parsed.records))
                known, last = await unit.store.known(review_id)
                records = dict(enumerate(parsed.records, last + 1))
                new = [Known(n, r.title, r.year, r.doi) for n, r in records.items()]
                duplicates = await asyncio.to_thread(find_duplicates, known, new)
                if await unit.store.finish_import(import_id, parsed, len(duplicates)):
                    await unit.store.add_records(review_id, file.source, records, duplicates)
                    await unit.jobs.add(EMBED_JOB, {"review_id": str(review_id)}, org_id)
        except (InvalidInput, LimitReached) as e:
            await self._fail(org_id, import_id, e.message)

    async def give_up_import(self, org_id: UUID, import_id: UUID) -> None:
        await self._fail(org_id, import_id, "The app failed while reading this file.")

    async def _fail(self, org_id: UUID, import_id: UUID, error: str) -> None:
        async with self._units(Viewer(org_id, None)) as unit:
            await unit.store.fail_import(import_id, error)

    async def embed(self, org_id: UUID, review_id: UUID) -> None:
        for _ in range(BATCHES_PER_JOB):
            async with self._units(Viewer(org_id, None)) as unit:
                waiting = await unit.store.without_embedding(review_id, EMBED_AT_ONCE)
            if not waiting:
                return
            vectors = await self._embedder.embed([text[:EMBEDDED_CHARS] for text in waiting.values()])
            async with self._units(Viewer(org_id, None)) as unit:
                await unit.store.save_embeddings(dict(zip(waiting, vectors, strict=True)))
        async with self._units(Viewer(org_id, None)) as unit:
            await unit.jobs.add(EMBED_JOB, {"review_id": str(review_id)}, org_id)

    # Records
    async def records(
        self, viewer: Viewer, review_id: UUID, show: RecordFilter, after: UUID | None, limit: int
    ) -> list[RecordView]:
        async with self._units(viewer) as unit:
            await existing_review(unit.store, review_id)
            return await unit.store.records(review_id, show, after, limit)

    async def record(self, viewer: Viewer, review_id: UUID, record_id: UUID) -> RecordView:
        async with self._units(viewer) as unit:
            return await existing_record(unit.store, review_id, record_id)

    async def not_duplicate(self, viewer: Viewer, review_id: UUID, record_id: UUID) -> RecordView:
        async with self._units(viewer) as unit:
            await existing_record(unit.store, review_id, record_id)
            if not await unit.store.not_duplicate(review_id, record_id):
                raise Conflict("This record is not marked as a duplicate.")
            await unit.jobs.add(EMBED_JOB, {"review_id": str(review_id)}, viewer.org_id)
            return await existing_record(unit.store, review_id, record_id)

    async def search(self, viewer: Viewer, review_id: UUID, text: str, limit: int) -> Found:
        """By words at once, and by meaning as soon as a job has read the search text."""
        text = " ".join(text.split())
        async with self._units(viewer) as unit:
            store = unit.store
            await existing_review(store, review_id)
            vector, material = await store.query_vector(text), await store.material(review_id)
            if vector is None and await store.want_query_vector(text):
                await unit.jobs.add(QUERY_JOB, {"text": text}, viewer.org_id)
            words = await store.matching_words(review_id, text, SEARCH_POOL)
            similar = await store.similar(review_id, vector, SEARCH_POOL) if vector else {}
            best = fuse(words, list(similar))[:limit]
            views = await store.views(best)
        hits = [Hit(views[i], i in words, similar.get(i)) for i in best]
        return Found(hits, Meaning.USED if vector else Meaning.PENDING, material.records - material.embedded)

    async def embed_query(self, org_id: UUID, text: str) -> None:
        [vector] = await self._embedder.embed([text])
        async with self._units(Viewer(org_id, None)) as unit:
            await unit.store.save_query_vector(text, vector)


async def _check_room(store: ReviewStore, needed: int) -> None:
    await store.lock()
    limit = PLANS[await store.plan()].storage_items
    left = max(0, limit - await store.count_records())
    if needed > left:
        raise LimitReached(
            f"Your plan keeps {limit:,} records. There is room for {left:,} more, and this needs {needed:,}. "
            "Delete an old review or upgrade."
        )


