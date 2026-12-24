"""Reads records from RIS, PubMed (.nbib) and CSV exports."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from foundation.domain.errors import InvalidInput
from foundation.domain.files import decode_text, read_table

MAX_RECORDS = 20_000
LIMITS = {"title": 2_000, "abstract": 20_000, "authors": 5_000, "year": 10, "doi": 300}
RIS_LINE = re.compile(r"([A-Z][A-Z0-9])  - ?(.*)$")
NBIB_LINE = re.compile(r"([A-Z]{2,4}) *- (.*)$")
DOI = re.compile(r"10\.\d{4,9}/\S+")
YEAR = re.compile(r"\b(?:1[89]|20)\d{2}\b")
type Fields = dict[str, list[str]]


@dataclass(frozen=True)
class NewRecord:
    title: str
    abstract: str = ""
    authors: str = ""
    year: str = ""
    doi: str = ""


@dataclass(frozen=True)
class Parsed:
    records: list[NewRecord]
    skipped: int  # without a title
    shortened: int


def clean_doi(value: str) -> str:
    match = DOI.search(value)
    return match[0].rstrip(".,;").lower() if match else ""


def _year(value: str) -> str:
    match = YEAR.search(value)
    return match[0] if match else ""


def _tagged(content: str, pattern: re.Pattern[str], first_tag: str) -> list[Fields]:
    """Read a tagged format. Lines without a tag continue the previous field."""
    records: list[dict[str, list[list[str]]]] = [{}]
    lines: list[str] | None = None
    for line in content.splitlines():
        if match := pattern.match(line):
            tag = match[1]
            if tag in (first_tag, "ER"):
                records.append({})
            lines = None if tag == "ER" else [match[2].strip()]
            if lines is not None:
                records[-1].setdefault(tag, []).append(lines)
        elif lines is not None and line.strip():
            lines.append(line.strip())
    return [{tag: [" ".join(v) for v in values] for tag, values in r.items()} for r in records if r]


def _first(record: Fields, *tags: str) -> str:
    return next((value for tag in tags for value in record.get(tag, []) if value), "")


def _ris(content: str) -> Iterable[NewRecord]:
    for r in _tagged(content, RIS_LINE, "TY"):
        yield NewRecord(
            title=_first(r, "TI", "T1"), abstract=_first(r, "AB", "N2"),
            authors="; ".join(r.get("AU") or r.get("A1") or []), year=_year(_first(r, "PY", "Y1", "DA")),
            doi=clean_doi(_first(r, "DO")),
        )


def _nbib(content: str) -> Iterable[NewRecord]:
    for r in _tagged(content, NBIB_LINE, "PMID"):
        dois = [v for v in r.get("LID", []) + r.get("AID", []) if "[doi]" in v]
        yield NewRecord(
            title=_first(r, "TI"), abstract=_first(r, "AB"), authors="; ".join(r.get("FAU") or r.get("AU") or []),
            year=_year(_first(r, "DP")), doi=clean_doi(dois[0]) if dois else "",
        )


def _csv(data: bytes) -> Iterable[NewRecord]:
    columns, rows = read_table(data)

    def find(*names: str) -> str:
        return next((name for name in names if name in columns), "")

    title = find("title", "article title")
    if not title:
        raise InvalidInput("The CSV needs a 'title' column.")
    abstract, authors = find("abstract", "abstract note"), find("authors", "author")
    year, doi = find("year", "publication year"), find("doi")
    for row in rows:
        yield NewRecord(
            row[title], row.get(abstract, ""), row.get(authors, ""), _year(row.get(year, "")),
            clean_doi(row.get(doi, "")),
        )


def _read(filename: str, data: bytes) -> Iterable[NewRecord]:
    name = filename.lower()
    if name.endswith(".csv"):
        return _csv(data)
    if not name.endswith((".ris", ".nbib", ".txt")):
        raise InvalidInput("Use a .ris, .nbib or .csv file.")
    content = decode_text(data)
    if not name.endswith(".ris") and re.search(r"^PMID *- ", content, re.M):
        return _nbib(content)
    return _ris(content)


def parse(filename: str, data: bytes) -> Parsed:
    if b"\x00" in data:
        raise InvalidInput("This is not a text file.")
    kept, skipped, shortened = [], 0, 0
    for record in _read(filename, data):
        if not record.title:
            skipped += 1
            continue
        short = NewRecord(**{field: value[: LIMITS[field]] for field, value in vars(record).items()})
        shortened += short != record
        kept.append(short)
        if len(kept) > MAX_RECORDS:
            raise InvalidInput(f"The file has more than {MAX_RECORDS:,} records. Import it in parts.")
    if not kept:
        raise InvalidInput("No records with a title were found in this file.")
    return Parsed(kept, skipped, shortened)
