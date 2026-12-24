"""Synthetic abstracts for the review screener. Every record is invented.

Relevant means: older adults AND a gardening activity AND loneliness measured AND a comparison group. Most
irrelevant records meet some of these, so word matching alone does not separate them."""

from __future__ import annotations

import random
from typing import Any

OLDER = ["older adults", "care home residents", "retired people", "adults over 65", "people in later life"]
OTHER_PEOPLE = ["primary school children", "university students", "hospital nurses", "young offenders", "new parents"]
GARDEN = [
    "community gardening", "horticultural therapy", "an allotment programme", "indoor plant care",
    "a therapeutic garden course",
]
OTHER_ACTIVITY = [
    "choir singing", "video calling", "group walking", "pet visits", "a befriending service", "tai chi classes",
]
LONELY = ["loneliness", "social isolation", "perceived isolation", "feelings of being alone"]
OTHER_OUTCOME = [
    "vegetable intake", "grip strength", "blood pressure", "sleep quality", "attention scores", "soil health",
]
TRIAL = ["randomised trial", "controlled trial", "waiting-list comparison", "cluster trial"]
NO_COMPARISON = ["interview study", "single-group case description", "opinion piece", "study protocol"]
FAR = [
    "Drainage of clay soils under winter wheat", "Pricing models for parcel delivery",
    "Fatigue cracking in bridge decks", "Battery wear in delivery drones", "Tile adhesives in humid rooms",
    "Route planning for snow ploughs",
]


def article(noun: str) -> str:
    return f"{'an' if noun[0] in 'aeiou' else 'a'} {noun}"


def abstract(people: str, activity: str, outcome: str, design: str, rng: random.Random) -> str:
    verb = rng.choice(["We examined", "This paper reports on", "We evaluated", "The authors studied"])
    extra = rng.choice([f"Sessions ran weekly for {rng.randint(4, 26)} weeks.", "Delivery varied between sites.",
                        "Attendance was recorded by staff.", "Costs were also described."])
    return (f"{verb} {activity} for {people} in {article(design)} (n = {rng.randint(18, 420)}). "
            f"The main outcome was {outcome}. {extra} [Synthetic record]")


def make(count: int, relevant: int, seed: int) -> list[dict[str, Any]]:
    rng = random.Random(seed)
    rows = []
    for i in range(count):
        if i >= relevant and rng.random() < 0.3:
            topic = rng.choice(FAR)
            rows.append({"title": f"{topic}: invented report {i}", "relevant": 0,
                         "abstract": f"{topic} was modelled with {rng.randint(3, 90)} test cases. [Synthetic record]"})
            continue
        parts = [rng.choice(OLDER), rng.choice(GARDEN), rng.choice(LONELY), rng.choice(TRIAL)]
        if i >= relevant:
            for position in rng.sample(range(4), rng.choice([1, 1, 2, 3])):
                parts[position] = rng.choice([OTHER_PEOPLE, OTHER_ACTIVITY, OTHER_OUTCOME, NO_COMPARISON][position])
        people, activity, outcome, design = parts
        # Titles leave out one element, as real titles often do.
        pattern = rng.choice(["{a} and {o}: {d}", "{a} for {p}: {d}", "can {a} change {o} in {p}?"])
        title = pattern.format(a=activity, o=outcome, p=people, d=article(design))
        rows.append({"title": f"{title[0].upper()}{title[1:]} (invented {i})", "relevant": int(i < relevant),
                     "abstract": abstract(people, activity, outcome, design, rng)})
    rng.shuffle(rows)
    for number, row in enumerate(rows, 1):
        row.update(id=number, authors=f"Fictional, A. {number}", year=2005 + rng.randint(0, 19))
    return rows
