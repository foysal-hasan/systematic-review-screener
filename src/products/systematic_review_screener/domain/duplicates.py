"""Finds duplicate records. Conservative: a wrong merge can lose a relevant study."""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field

SHORT_TITLE = 15  # Letters. "Editorial" says nothing about whether two records are the same.
MAX_SAME_TITLE = 50  # Compared per title, so a file that repeats one title does not take quadratic time.


@dataclass(frozen=True)
class Known:
    """The parts of a record that tell whether it is a duplicate."""

    number: int
    title: str
    year: str
    doi: str
    key: str = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "key", title_key(self.title))


def title_key(title: str) -> str:
    """Letters and digits of every script. Without the others, two titles that share only an English subtitle would
    look equal."""
    plain = unicodedata.normalize("NFKD", title.casefold())
    base = "".join(c for c in plain if not unicodedata.combining(c))
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFC", base))


def is_duplicate(a: Known, b: Known) -> bool:
    """Same DOI, or same title with years at most one apart and no conflicting DOI."""
    if a.doi and b.doi:
        return a.doi == b.doi
    if a.key != b.key or len(a.key) < SHORT_TITLE:
        return False
    return not (a.year and b.year) or abs(int(a.year) - int(b.year)) <= 1


def find_duplicates(old: Sequence[Known], new: Sequence[Known]) -> dict[int, int]:
    """Map each new duplicate's number to the earlier record it repeats. Old records are never called duplicates,
    because they may have votes."""
    by_doi: dict[str, Known] = {}
    by_title: dict[str, list[Known]] = defaultdict(list)

    def remember(record: Known) -> None:
        if record.doi:
            by_doi.setdefault(record.doi, record)
        if len(record.key) >= SHORT_TITLE and len(by_title[record.key]) < MAX_SAME_TITLE:
            by_title[record.key].append(record)

    for record in old:
        remember(record)
    duplicates: dict[int, int] = {}
    for record in new:
        same_doi = by_doi.get(record.doi) if record.doi else None
        original = same_doi or next((c for c in by_title.get(record.key, []) if is_duplicate(c, record)), None)
        if original:
            duplicates[record.number] = original.number
        else:
            remember(record)
    return duplicates
