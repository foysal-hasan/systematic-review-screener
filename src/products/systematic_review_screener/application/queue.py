"""Each reviewer's queue of abstracts. Its order is learned from decided records and the reviewer's own votes. The
undecided votes of others are left out, because an order made from them would give them away."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from foundation.application.ports import Embedder
from products.systematic_review_screener.domain.ranking import Method, first_in_order, fuse, question_text
from products.systematic_review_screener.domain.reviews import Card, WorkStatus

from .library import existing_review
from .ports import Ranker, ReviewUnits, Viewer

RANK_JOB = "systematic_review_screener.rank"


@dataclass(frozen=True)
class Next:
    record: Card | None
    remaining: int
    order: Method
    is_check: bool  # A random check is running, and its records come first.
    is_ordering: bool  # A better order is being made.


class Queue:
    def __init__(self, units: ReviewUnits, embedder: Embedder, ranker: Ranker):
        self._units, self._embedder, self._ranker = units, embedder, ranker

    async def next(self, viewer: Viewer, review_id: UUID) -> Next:
        async with self._units(viewer) as unit:
            await existing_review(unit.store, review_id)
            ranking, material = await unit.store.ranking(review_id), await unit.store.material(review_id)
            is_ordering = ranking is not None and ranking.status is WorkStatus.WORKING
            if material.records and not is_ordering and (ranking is None or ranking.is_stale(material)):
                run = await unit.store.start_ranking(review_id, material)
                if run is not None:
                    payload = {"review_id": str(review_id), "user_id": str(viewer.user_id), "run": run}
                    await unit.jobs.add(RANK_JOB, payload, viewer.org_id)
                is_ordering = True
            check = await unit.store.check(review_id)
            sample = check.sample if check and check.is_running else ()
            waiting = await unit.store.open_abstracts(review_id)
            number = first_in_order(waiting, sample, await unit.store.order(review_id))
            card = None if number is None else await unit.store.card(review_id, number)
        return Next(card, len(waiting), ranking.method if ranking else Method.IMPORT, bool(sample), is_ordering)

    async def rank(self, viewer: Viewer, review_id: UUID, run: int) -> None:
        async with self._units(viewer) as unit:
            review, ranking = await unit.store.review(review_id), await unit.store.ranking(review_id)
            if review is None or ranking is None or ranking.status is not WorkStatus.WORKING:
                return
            documents, labels = await unit.store.documents(review_id), await unit.store.labels(review_id)
        question = question_text(review)
        texts = [f"{d.title} {d.title} {d.abstract}" for d in documents]  # The title counts twice.
        by_position = {i: labels[d.number] for i, d in enumerate(documents) if d.number in labels}
        order = await self._ranker.rank(texts, by_position, question)
        if order is None:
            await self.give_up(viewer, review_id, run)
            return
        numbers = [documents[i].number for i in order.learned or order.words]
        method = Method.LEARNED if order.learned else Method.WORDS
        near = [] if order.learned else await self._by_meaning(viewer, review_id, question)
        if near:
            numbers, method = fuse(numbers, near), Method.WORDS_AND_MEANING
        async with self._units(viewer) as unit:
            await unit.store.save_ranking(review_id, run, method, numbers)

    async def _by_meaning(self, viewer: Viewer, review_id: UUID, question: str) -> list[int]:
        [vector] = await self._embedder.embed([question])
        async with self._units(viewer) as unit:
            return await unit.store.nearest(review_id, vector)

    async def give_up(self, viewer: Viewer, review_id: UUID, run: int) -> None:
        """The last order stays in use until records or decisions change."""
        async with self._units(viewer) as unit:
            await unit.store.save_ranking(review_id, run, Method.IMPORT, None)
