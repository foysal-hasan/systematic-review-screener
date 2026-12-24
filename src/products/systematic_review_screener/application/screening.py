"""Blind voting, and decisions about conflicts.

Nobody learns about another person's vote before the record is decided. A person who voted is not even told that
there is a conflict, because together with their own vote that would reveal the other one. So a conflict is decided
by somebody who did not vote on it, and every refusal reads the same whatever the reason."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from foundation.application.ports import LanguageModel
from foundation.domain.errors import Conflict, InvalidInput, LimitReached, NotFound, Unavailable
from products.systematic_review_screener.domain.opinion import (
    INSTRUCTIONS,
    Assessment,
    Opinion,
    build_prompt,
    verify,
)
from products.systematic_review_screener.domain.outcomes import agreed
from products.systematic_review_screener.domain.reviews import (
    VOTES_NEEDED,
    Card,
    Choice,
    Decision,
    RecordState,
    RecordView,
    Review,
    Stage,
)

from . import ports
from .library import NO_RECORD, existing_record, existing_review
from .ports import OpinionState, ReviewStore, ReviewUnits, Viewer

PRODUCT = "systematic-review-screener"
OPINION_JOB = "systematic_review_screener.opinion"
ATTEMPTS = 2
NOT_OPEN = "This record is not waiting for a decision that you can make."


@dataclass(frozen=True)
class OpenConflict:
    conflict: ports.Conflict
    opinion: OpinionState | None


class Screening:
    def __init__(self, units: ReviewUnits, model: LanguageModel):
        self._units, self._model = units, model

    async def vote(
        self, viewer: Viewer, review_id: UUID, record_id: UUID, stage: Stage, choice: Choice, reason: str
    ) -> RecordView:
        async with self._units(viewer) as unit:
            state = await _lock(unit.store, review_id, record_id)
            if stage is Stage.FULLTEXT and choice is Choice.MAYBE:
                raise InvalidInput("Decide include or exclude for a full text.")
            _check_stage(state, stage, choice is Choice.EXCLUDE, reason)
            if state.decisions[stage]:
                raise Conflict("This record is decided already, so votes are closed.")
            if not state.has_my_vote[stage] and state.votes[stage] >= VOTES_NEEDED:
                raise Conflict("Two other people have voted on this record already.")
            votes = await unit.store.save_vote(record_id, stage, choice, reason if choice is Choice.EXCLUDE else "")
            if stage is Stage.ABSTRACT:
                await unit.store.drop_opinion(record_id)  # It was about the old votes.
            if outcome := agreed(stage, votes):
                await unit.store.settle(record_id, stage, *outcome, None)
            return await existing_record(unit.store, review_id, record_id)

    async def conflicts(
        self, viewer: Viewer, review_id: UUID, after: UUID | None, limit: int
    ) -> list[OpenConflict]:
        async with self._units(viewer) as unit:
            await existing_review(unit.store, review_id)
            found = await unit.store.conflicts(review_id, after, limit)
            opinions = {o.record_id: o for o in await unit.store.opinions([c.id for c in found])}
        return [OpenConflict(c, opinions.get(c.id) if c.stage is Stage.ABSTRACT else None) for c in found]

    async def decide(
        self, viewer: Viewer, review_id: UUID, record_id: UUID, stage: Stage, decision: Decision, reason: str,
        replaces: Decision | None,
    ) -> RecordView:
        """Decide a conflict, or correct a decision that everybody can see. `replaces` is the decision on screen."""
        async with self._units(viewer) as unit:
            state = await _lock(unit.store, review_id, record_id)
            _check_stage(state, stage, decision is Decision.EXCLUDE, reason)
            if state.decisions[stage] != replaces or not (replaces or _may_decide(state, stage)):
                raise Conflict(NOT_OPEN)
            if stage is Stage.ABSTRACT and state.decisions[Stage.FULLTEXT]:
                raise Conflict("The full text of this record is decided, so its abstract stays included.")
            kept = reason if decision is Decision.EXCLUDE else ""
            await unit.store.settle(record_id, stage, decision, kept, viewer.name)
            return await existing_record(unit.store, review_id, record_id)

    async def fulltexts(self, viewer: Viewer, review_id: UUID, after: UUID | None, limit: int) -> list[RecordView]:
        async with self._units(viewer) as unit:
            await existing_review(unit.store, review_id)
            return await unit.store.fulltexts(review_id, after, limit)

    async def set_retrieved(
        self, viewer: Viewer, review_id: UUID, record_id: UUID, retrieved: bool | None
    ) -> RecordView:
        async with self._units(viewer) as unit:
            state = await _lock(unit.store, review_id, record_id)
            if state.decisions[Stage.ABSTRACT] is not Decision.INCLUDE:
                raise InvalidInput("Only records that passed abstract screening need a full text.")
            if state.decisions[Stage.FULLTEXT]:
                raise Conflict("This full text is decided already.")
            await unit.store.set_retrieved(record_id, retrieved)
            return await existing_record(unit.store, review_id, record_id)

    # The AI's opinion on a conflict
    async def ask_opinion(self, viewer: Viewer, review_id: UUID, record_id: UUID) -> OpinionState:
        """Never decides anything."""
        async with self._units(viewer) as unit:
            state = await _lock(unit.store, review_id, record_id)
            if state.is_duplicate or not _may_decide(state, Stage.ABSTRACT):
                raise Conflict(NOT_OPEN)
            opinion_id = await unit.store.start_opinion(record_id, viewer.name)
            if opinion_id is None:
                raise Conflict("There is an opinion already, or it is being written.")
            await unit.jobs.add(OPINION_JOB, {"opinion_id": str(opinion_id)}, viewer.org_id)
            [opinion] = await unit.store.opinions([record_id])
            return opinion

    async def write_opinion(self, org_id: UUID, opinion_id: UUID) -> None:
        async with self._units(Viewer(org_id, None)) as unit:
            task = await unit.store.opinion_task(opinion_id)
            if task is None:
                return
            review, plan = await existing_review(unit.store, task[0]), await unit.store.plan()
        opinion, error = None, None
        try:
            opinion = await self._ask(org_id, plan, review, task[1])
        except (LimitReached, Unavailable) as e:
            error = e.message
        async with self._units(Viewer(org_id, None)) as unit:
            await unit.store.save_opinion(opinion_id, opinion, error)

    async def _ask(self, org_id: UUID, plan: str, review: Review, card: Card) -> Opinion:
        """Asks once more if a quote is not in the record. What still fails is shown as unclear."""
        record = f"{card.title}\n{card.abstract}"
        problems: list[str] = []
        for _ in range(ATTEMPTS):
            answer = await self._model.structured(
                org_id=org_id, plan=plan, product=PRODUCT, system=INSTRUCTIONS,
                prompt=build_prompt(review.question, review.criteria, record, problems), schema=Assessment,
            )
            opinion = verify(answer, review.criteria, record)
            problems = opinion.problems
            if not problems:
                break
        return opinion

    async def give_up_opinion(self, org_id: UUID, opinion_id: UUID) -> None:
        async with self._units(Viewer(org_id, None)) as unit:
            await unit.store.save_opinion(opinion_id, None, "The app failed while asking the AI.")


async def _lock(store: ReviewStore, review_id: UUID, record_id: UUID) -> RecordState:
    state = await store.lock_record(review_id, record_id)
    if state is None:
        raise NotFound(NO_RECORD)
    return state


def _may_decide(state: RecordState, stage: Stage) -> bool:
    return state.in_conflict(stage) and not state.has_my_vote[stage]


def _check_stage(state: RecordState, stage: Stage, is_exclusion: bool, reason: str) -> None:
    if state.is_duplicate:
        raise InvalidInput("This record is a duplicate and is not screened.")
    if stage is Stage.FULLTEXT:
        if state.decisions[Stage.ABSTRACT] is not Decision.INCLUDE:
            raise InvalidInput("This record has not passed title and abstract screening.")
        if state.retrieved is False:
            raise InvalidInput("The full text is marked as not retrieved.")
        if is_exclusion and not reason:
            raise InvalidInput("Give a reason for excluding a full text.")
