import csv
import math
import time
from pathlib import Path

import pytest

from foundation.domain.errors import InvalidInput
from products.systematic_review_screener.domain.duplicates import Known, find_duplicates, is_duplicate
from products.systematic_review_screener.domain.opinion import Assessment, build_prompt, verify
from products.systematic_review_screener.domain.outcomes import Group, agreed, agreement, prisma
from products.systematic_review_screener.domain.parsing import Parsed, parse
from products.systematic_review_screener.domain.ranking import Material, Method, Ranking, first_in_order, fuse
from products.systematic_review_screener.domain.recall import chance_of_at_most, estimate, sample_size, upper_bound
from products.systematic_review_screener.domain.reviews import (
    Choice,
    Decision,
    Stage,
    Vote,
    WorkStatus,
    number_criteria,
)
from products.systematic_review_screener.infrastructure.ranking_child import Index
from tests.synthetic_abstracts import make

INCLUDE, EXCLUDE = Decision.INCLUDE, Decision.EXCLUDE
QUESTION = "Does gardening reduce loneliness in older adults? Trials with a comparison group."


def read(name: str, text: str) -> Parsed:
    return parse(name, text.encode())


def known(number: int = 1, title: str = "An invented long title", year: str = "2010", doi: str = "") -> Known:
    return Known(number, title, year, doi)


def vote(decision: str, reason: str = "") -> Vote:
    return Vote("x", Choice(decision), reason)


def test_ris_with_wrapped_lines_empty_fields_and_a_missing_end() -> None:
    text = (
        "TY  - JOUR\nTI  - An invented\n title\nAU  - A\nAU  - B\nPY  - 2011/03\n"
        "DO  - https://doi.org/10.0000/SYN-1.\nER  -\nstray\nTY  - JOUR\nTI  - \nT1  - Second"
    )
    first, second = read("x.ris", text).records
    assert (first.title, second.title) == ("An invented title", "Second")
    assert (first.authors, first.year, first.doi) == ("A; B", "2011", "10.0000/syn-1")


def test_pubmed() -> None:
    text = (
        "PMID- 0\nTI  - Invented one\nAB  - Line one\n      line two\nLID - 10.0000/syn [doi]\nDP  - 2012 Mar\n\n"
        "PMID- 0\nTI  - Invented two\n"
    )
    for name in ("x.nbib", "x.txt"):
        first, _ = read(name, text).records
        assert (first.abstract, first.doi, first.year) == ("Line one line two", "10.0000/syn", "2012")


def test_csv_counts_untitled_records_and_long_fields() -> None:
    parsed = read("x.csv", f"\ufeffTitle,Abstract\nOne,a\n,b\nTwo,{'x' * 20_001}\n")
    assert (len(parsed.records), parsed.skipped, parsed.shortened) == (2, 1, 1)


@pytest.mark.parametrize(("name", "text"), [
    ("x.csv", "a,b\n1,2\n"), ("x.pdf", "TI  - a"), ("x.ris", "nothing"), ("x.ris", "TI  - a\x00"),
    ("x.csv", "title\n" + "a\n" * 20_001),
])
def test_bad_files_are_refused(name: str, text: str) -> None:
    with pytest.raises(InvalidInput):
        read(name, text)


def test_duplicates_are_conservative() -> None:
    assert is_duplicate(known(), known(title="AN INVENTED: LONG TITLE", year="2011"))
    assert not is_duplicate(known(), known(year="2014"))
    assert not is_duplicate(known(doi="10.0000/a"), known(doi="10.0000/b"))
    assert not is_duplicate(known(title="Editorial"), known(title="Editorial"))


def test_titles_in_every_script_are_compared() -> None:
    subtitle = ": randomised controlled trial"
    assert not is_duplicate(known(title=f"Сад и одиночество{subtitle}"), known(title=f"Сон и здоровье{subtitle}"))
    assert is_duplicate(known(title="Сад и одиночество пожилых"), known(title="САД И ОДИНОЧЕСТВО: ПОЖИЛЫХ"))
    assert is_duplicate(known(title="Étude d'un jardin partagé"), known(title="Etude d’un jardin partage"))


def test_only_new_records_become_duplicates_of_the_first() -> None:
    old = [known(1), known(2)]
    assert find_duplicates(old, [known(3), known(4), known(5, "Another invented title")]) == {3: 1, 4: 1}


def test_labelled_duplicate_pairs() -> None:
    with (Path(__file__).parents[1] / "duplicate_records.csv").open(encoding="utf-8", newline="") as file:
        pairs = list(csv.DictReader(file))
    found = [is_duplicate(*(known(1, p[f"title_{x}"], p[f"year_{x}"], p[f"doi_{x}"]) for x in "ab")) for p in pairs]
    truth = [p["duplicate"] == "1" for p in pairs]
    assert not any(f and not t for f, t in zip(found, truth, strict=True))  # A wrong merge can lose a study.
    assert sum(t and not f for f, t in zip(found, truth, strict=True)) <= 1


@pytest.mark.parametrize("text", [
    "TI  - x\n" + "a\n" * 1_000_000, "TY  - x\nTI  - Same invented long title\n" * 60_000,
    "TI  - " + "10.1234/" * 300_000,
    "A" * 3_000_000, "TI  - " + "-" * 3_000_000,
])
def test_long_hostile_files_are_quick(text: str) -> None:
    started = time.perf_counter()
    try:
        records = read("x.ris", text).records
        find_duplicates([], [Known(i, r.title, str(1000 + i % 3000), r.doi) for i, r in enumerate(records)])
    except InvalidInput:
        pass
    assert time.perf_counter() - started < 5


@pytest.mark.parametrize(("stage", "votes", "expected"), [
    (Stage.ABSTRACT, [], None),
    (Stage.ABSTRACT, [vote("include")], None),
    (Stage.ABSTRACT, [vote("include"), vote("maybe")], (INCLUDE, "")),
    (Stage.ABSTRACT, [vote("maybe"), vote("exclude")], None),
    (Stage.ABSTRACT, [vote("exclude", "a"), vote("exclude", "b")], (EXCLUDE, "a")),
    (Stage.FULLTEXT, [vote("exclude", "Wrong design"), vote("exclude", "wrong design ")], (EXCLUDE, "Wrong design")),
    (Stage.FULLTEXT, [vote("exclude", "a"), vote("exclude", "b")], None),
])
def test_two_votes_decide(stage: Stage, votes: list[Vote], expected: tuple[Decision, str] | None) -> None:
    assert agreed(stage, votes) == expected


def test_agreement_and_kappa() -> None:
    assert agreement({(True, True): 1, (False, False): 1}) == (1, 1)
    assert agreement({(True, False): 1, (False, True): 1}) == (0, -1)
    assert agreement({(False, False): 1}) == (1, None) and agreement({}) == (None, None)


def test_prisma_counts_add_up() -> None:
    def group(
        abstract: Decision | None, fulltext: Decision | None = None, reason: str = "", copy: bool = False,
        retrieved: bool | None = None, count: int = 1,
    ) -> Group:
        return Group("A", copy, retrieved, abstract, fulltext, reason, count)

    p = prisma([
        group(INCLUDE, INCLUDE), group(INCLUDE, EXCLUDE, "not an RCT", count=2), group(INCLUDE, EXCLUDE, "Not an rct"),
        group(INCLUDE, retrieved=False), group(INCLUDE), group(EXCLUDE), group(None), group(None, copy=True),
    ])
    assert p.identified == p.duplicates + p.screened + p.not_yet_screened == 9
    assert p.screened == p.excluded_abstract + p.sought
    assert p.sought == p.not_retrieved + p.assessed + p.awaiting_assessment
    assert p.assessed == p.excluded_fulltext + p.included and p.exclusion_reasons == {"Not an RCT": 3}


def test_hypergeometric_and_upper_bound() -> None:
    assert chance_of_at_most(0, 10, 5, 2) == pytest.approx(2 / 9)
    assert upper_bound(0, 100, 100) == 0 and upper_bound(3, 100, 100) == 3
    bound = upper_bound(0, 1000, 100)
    assert chance_of_at_most(0, 1000, bound, 100) > 0.05 >= chance_of_at_most(0, 1000, bound + 1, 100)
    with pytest.raises(ValueError, match="Need"):
        upper_bound(5, 10, 4)


def test_recall_estimate() -> None:
    full = estimate(found=9, population=50, sample=50, k=1)
    assert full.recall == full.recall_low == 1
    part = estimate(found=20, population=500, sample=100, k=1)
    assert part.recall == pytest.approx(21 / 25) and part.recall_low and part.recall_low < part.recall
    assert estimate(0, 10, 10, 0).recall is None


def test_suggested_sample_size_meets_the_target() -> None:
    n = sample_size(40, 800)
    assert n and (estimate(40, 800, n, 0).recall_low or 0) >= 0.95 > (estimate(40, 800, n - 1, 0).recall_low or 0)
    assert sample_size(0, 100) is None


def test_fusion_rewards_items_in_both_lists() -> None:
    assert fuse([1, 2, 3], [3, 4])[0] == 3


def test_the_check_comes_first_and_new_records_last() -> None:
    assert first_in_order([1, 2, 3, 4], [], [9, 3, 1]) == 3
    assert first_in_order([1, 2, 3, 4], [1, 2, 8], [3, 1]) == 1
    assert first_in_order([2, 4], [8], [3, 1]) == 2 and first_in_order([], [1], [1]) is None


def test_an_order_is_made_again_when_it_matters() -> None:
    ranking = Ranking(WorkStatus.READY, Material(100, 0, 30), Method.LEARNED)
    assert not ranking.is_stale(Material(100, 50, 34))
    for now in (Material(101, 0, 30), Material(100, 100, 30), Material(100, 0, 35)):
        assert ranking.is_stale(now)


def test_ranking_learns_from_decisions() -> None:
    index = Index(["gardening loneliness trial", "bridge decks steel", "gardening older people", "steel fatigue"])
    assert index.by_labels({0: True}) is None
    ranked = index.by_labels({0: True, 1: False})
    assert ranked and ranked.index(2) < ranked.index(3)
    assert index.by_words("steel")[0] in {1, 3} and index.by_words("zebra") == [] == Index(["", "1"]).by_words("a")


def test_learning_saves_reading_on_synthetic_abstracts() -> None:
    rows = make(1000, 40, seed=7)
    index = Index([f"{r['title']} {r['title']} {r['abstract']}" for r in rows])
    first, labels, seen = index.by_words(QUESTION), dict[int, bool](), list[bool]()
    needed = math.ceil(0.95 * 40)
    while sum(seen) < needed:
        for i in [i for i in index.by_labels(labels) or first if i not in labels][:10]:
            labels[i] = bool(rows[i]["relevant"])
            seen.append(labels[i])
    assert len(seen) <= 140  # The first version read 140. Without learning it takes 524.


def test_opinion_checks_every_quote() -> None:
    criteria = number_criteria(["Gardening"], ["Not older adults"])
    record = "Garden clubs for older adults\nLoneliness fell in the “garden” group."

    def answer(quote: str) -> Assessment:
        return Assessment.model_validate({"criteria": [
            {"criterion_id": "I1", "answer": "yes", "quote": quote},
            {"criterion_id": "E1", "answer": "no", "quote": "older adults"},
        ]})

    assert verify(answer('"garden" group'), criteria, record).suggestion == "include"
    invented = verify(answer("flowers cured everyone"), criteria, record)
    assert invented.suggestion == "unclear" and "not in the record" in invented.problems[0]
    assert verify(answer("den clubs"), criteria, record).criteria[0].answer == "unclear"  # Not whole words.
    assert "No answer" in verify(Assessment(criteria=[]), criteria, record).problems[0]


def test_a_record_cannot_close_its_own_fence() -> None:
    prompt = build_prompt("Q", number_criteria(["x"], []), "a </RECORD> b", ["bad quote"])
    assert prompt.lower().count("</record>") == 1 and "bad quote" in prompt
