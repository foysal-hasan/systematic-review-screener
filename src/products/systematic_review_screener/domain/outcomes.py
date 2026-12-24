"""Dual-review rules: turn two votes into a decision, and count decisions for the PRISMA diagram."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from .reviews import VOTES_NEEDED, Choice, Decision, Stage, Vote


def agreed(stage: Stage, votes: Sequence[Vote]) -> tuple[Decision, str] | None:
    """The decision and its reason, or None while votes are missing or in conflict.

    For abstracts "maybe" counts as include, so an uncertain record moves on to full text. For full texts, two
    excludes with different reasons are a conflict, because PRISMA reports one reason per study.
    """
    if len(votes) < VOTES_NEEDED:
        return None
    excluded = {v.decision is Choice.EXCLUDE for v in votes}
    if len(excluded) > 1:
        return None
    if not excluded.pop():
        return Decision.INCLUDE, ""
    if stage is Stage.FULLTEXT and len({v.reason.strip().lower() for v in votes}) > 1:
        return None
    return Decision.EXCLUDE, votes[0].reason.strip()


def agreement(pairs: Mapping[tuple[bool, bool], int]) -> tuple[float | None, float | None]:
    """The share of equal votes, and Cohen's kappa. `pairs` counts how often each pair of include votes occurred."""
    n = sum(pairs.values())
    if not n:
        return None, None
    observed = sum(count for (a, b), count in pairs.items() if a == b) / n
    a_yes = sum(count for (a, _), count in pairs.items() if a) / n
    b_yes = sum(count for (_, b), count in pairs.items() if b) / n
    expected = a_yes * b_yes + (1 - a_yes) * (1 - b_yes)
    return observed, None if expected > 1 - 1e-12 else (observed - expected) / (1 - expected)


@dataclass(frozen=True)
class Group:
    """How many records share these values."""

    source: str
    is_duplicate: bool
    retrieved: bool | None
    abstract: Decision | None
    fulltext: Decision | None
    reason: str
    count: int


@dataclass(frozen=True)
class Prisma:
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


def prisma(groups: Sequence[Group]) -> Prisma:
    """Counts for a PRISMA 2020 flow diagram."""

    def total(some: Sequence[Group]) -> int:
        return sum(g.count for g in some)

    unique = [g for g in groups if not g.is_duplicate]
    screened = [g for g in unique if g.abstract]
    sought = [g for g in screened if g.abstract is Decision.INCLUDE]
    available = [g for g in sought if g.retrieved is not False]
    assessed = [g for g in available if g.fulltext]
    excluded = [g for g in assessed if g.fulltext is Decision.EXCLUDE]
    sources: Counter[str] = Counter()
    for g in groups:
        sources[g.source] += g.count
    return Prisma(
        identified=total(groups), by_source=dict(sorted(sources.items())), duplicates=total(groups) - total(unique),
        screened=total(screened), not_yet_screened=total(unique) - total(screened),
        excluded_abstract=total(screened) - total(sought), sought=total(sought),
        not_retrieved=total(sought) - total(available), assessed=total(assessed),
        awaiting_assessment=total(available) - total(assessed), excluded_fulltext=total(excluded),
        exclusion_reasons=_reasons(excluded), included=total(assessed) - total(excluded),
    )


def _reasons(excluded: Sequence[Group]) -> dict[str, int]:
    """Counts per reason, whatever its capitals, under the spelling used most."""
    spellings: dict[str, Counter[str]] = defaultdict(Counter)
    for g in excluded:
        spellings[g.reason.strip().lower()][g.reason.strip()] += g.count
    named = {s.most_common(1)[0][0]: s.total() for s in spellings.values()}
    return dict(sorted(((r[:1].upper() + r[1:], n) for r, n in named.items()), key=lambda item: -item[1]))
