"""Progress, the PRISMA counts, the recall check and the export. All of them count decided records only: a number
that changed with a single vote would reveal that vote."""

from __future__ import annotations

import asyncio
import random
from dataclasses import dataclass
from uuid import UUID

from foundation.domain.errors import Conflict
from foundation.domain.files import write_table
from products.systematic_review_screener.domain.outcomes import Prisma, agreement, prisma
from products.systematic_review_screener.domain.recall import Estimate, estimate, sample_size
from products.systematic_review_screener.domain.reviews import Stage

from .library import existing_review
from .ports import Check, ReviewUnits, Viewer

EXPORT_COLUMNS = (
    "number", "source", "title", "authors", "year", "doi", "duplicate_of", "abstract_decision", "abstract_reason",
    "abstract_decided_by", "abstract_votes", "full_text_retrieved", "fulltext_decision", "fulltext_reason",
    "fulltext_decided_by", "fulltext_votes",
)


@dataclass(frozen=True)
class StageAgreement:
    double_reviewed: int
    agreement: float | None
    kappa: float | None


@dataclass(frozen=True)
class CheckStatus:
    check: Check
    estimate: Estimate | None  # once every record of the sample is decided


@dataclass(frozen=True)
class Progress:
    prisma: Prisma
    stages: dict[Stage, StageAgreement]
    conflicts_for_me: int
    check: CheckStatus | None
    suggested_check: int | None


class Reporting:
    def __init__(self, units: ReviewUnits):
        self._units = units

    async def progress(self, viewer: Viewer, review_id: UUID) -> Progress:
        async with self._units(viewer) as unit:
            await existing_review(unit.store, review_id)
            counts = prisma(await unit.store.groups(review_id))
            pairs = {stage: await unit.store.vote_pairs(review_id, stage) for stage in Stage}
            conflicts, check = await unit.store.count_conflicts(review_id), await unit.store.check(review_id)
        suggested = await asyncio.to_thread(sample_size, counts.sought, counts.not_yet_screened)
        return Progress(
            prisma=counts,
            stages={stage: StageAgreement(sum(p.values()), *agreement(p)) for stage, p in pairs.items()},
            conflicts_for_me=conflicts,
            check=await asyncio.to_thread(_status, check) if check else None,
            suggested_check=suggested,
        )

    async def start_check(self, viewer: Viewer, review_id: UUID, size: int) -> CheckStatus:
        """Draw a random sample of undecided records and put it at the front of every queue."""
        async with self._units(viewer) as unit:
            await existing_review(unit.store, review_id)
            await unit.store.lock_review(review_id)
            current = await unit.store.check(review_id)
            if current and current.is_running:
                raise Conflict("Finish the current check before you start another.")
            undecided, decided = await unit.store.by_decision(review_id)
            if not undecided:
                raise Conflict("Every record is screened, so there is nothing to check.")
            sample = random.SystemRandom().sample(undecided, min(size, len(undecided)))
            await unit.store.add_check(review_id, len(undecided), sorted(sample), decided)
            check = await unit.store.check(review_id)
        assert check is not None  # noqa: S101
        return _status(check)

    async def export_csv(self, viewer: Viewer, review_id: UUID) -> str:
        async with self._units(viewer) as unit:
            await existing_review(unit.store, review_id)
            rows = await unit.store.export(review_id)
        return await asyncio.to_thread(write_table, [EXPORT_COLUMNS, *rows])


def _status(check: Check) -> CheckStatus:
    if check.is_running:
        return CheckStatus(check, None)
    return CheckStatus(check, estimate(check.found_before, check.population, len(check.sample), check.sample_relevant))
