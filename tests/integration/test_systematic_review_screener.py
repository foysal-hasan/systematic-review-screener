import asyncio
import csv
import io
import json
from typing import Any

import httpx
import pytest

from foundation.domain.errors import Unavailable
from foundation.domain.plans import PLANS
from products.systematic_review_screener.application.ports import RecordFilter, Viewer
from products.systematic_review_screener.domain.reviews import Stage
from products.systematic_review_screener.infrastructure.store import PostgresReviews
from tests.conftest import World
from tests.people import add_colleague, program_for, remove_colleague

pytestmark = [pytest.mark.anyio, pytest.mark.integration]
BASE = "/api/v1/systematic-review-screener"
CSV = (
    "title,abstract\nGarden clubs for older adults,Loneliness fell in the garden group.\n"
    "Bridge decks and steel,Fatigue was modelled.\nIndoor plants in care homes,We measured isolation.\n"
    "Snow plough routes,Costs were lower.\n"
)
REVIEW = {
    "name": "R", "question": "Does gardening reduce loneliness?", "include": ["Gardening"],
    "exclude": ["Not older adults"],
}
TABLES = ("reviews", "imports", "records", "votes", "opinions", "checks", "rankings", "queries")


def answer(quote: str = "garden group") -> dict[str, Any]:
    return {"criteria": [
        {"criterion_id": "I1", "answer": "yes", "quote": quote},
        {"criterion_id": "E1", "answer": "no", "quote": "older adults"},
    ]}


async def add_file(world: World, client: httpx.AsyncClient, url: str, text: str, source: str = "A") -> dict[str, Any]:
    response = await client.post(f"{url}/imports", data={"source": source}, files={"file": ("a.csv", text.encode())})
    assert response.status_code == 202 and response.json()[0]["status"] == "working", response.text
    await world.work()
    return (await client.get(f"{url}/imports")).json()[0]


async def start(world: World, client: httpx.AsyncClient, text: str = CSV) -> str:
    response = await client.post(f"{BASE}/reviews", json=REVIEW)
    assert response.status_code == 201, response.text
    url = f"{BASE}/reviews/{response.json()['id']}"
    await add_file(world, client, url, text)
    return url


async def team(world: World) -> tuple[httpx.AsyncClient, httpx.AsyncClient, httpx.AsyncClient]:
    ann = await world.sign_up("ann@example.com")
    return ann, await add_colleague(world, ann, "ben@example.com"), await add_colleague(world, ann, "cat@example.com")


async def records(client: httpx.AsyncClient, url: str) -> list[dict[str, Any]]:
    return (await client.get(f"{url}/records")).json()


async def record_urls(client: httpx.AsyncClient, url: str) -> list[str]:
    return [f"{url}/records/{r['id']}" for r in await records(client, url)]


async def vote(
    client: httpx.AsyncClient, record: str, decision: str, stage: str = "abstract", reason: str = ""
) -> httpx.Response:
    return await client.post(f"{record}/vote", json={"stage": stage, "decision": decision, "reason": reason})


async def decide(client: httpx.AsyncClient, record: str, decision: str, **body: Any) -> httpx.Response:
    return await client.post(f"{record}/decision", json={"stage": "abstract", "decision": decision} | body)


async def everything(world: World, client: httpx.AsyncClient, url: str, record: str) -> dict[str, Any]:
    """Every answer that this person can get about the review."""
    paths = {
        "review": url, "records": f"{url}/records", "record": record, "undecided": f"{url}/records?show=undecided",
        "included": f"{url}/records?show=included", "excluded": f"{url}/records?show=excluded",
        "next": f"{url}/next", "conflicts": f"{url}/conflicts", "fulltexts": f"{url}/fulltexts",
        "progress": f"{url}/progress", "search": f"{url}/search?q=garden", "imports": f"{url}/imports",
        "duplicates": f"{url}/records?show=duplicates",
    }
    await client.get(f"{url}/next")
    await client.get(paths["search"])
    await world.work()  # So that the order and the search do not depend on when a job ran.
    answers = {name: (await client.get(path)).json() for name, path in paths.items()}
    answers["export"] = (await client.get(f"{url}/export.csv")).text
    for name, response in (
        ("decide", await decide(client, record, "include")), ("opinion", await client.post(f"{record}/opinion")),
        ("correct", await decide(client, record, "include", replaces="exclude")),
    ):
        answers[name] = [response.status_code, response.json()]
    return answers


async def test_a_reviewer_learns_nothing_about_the_other_vote_until_the_decision(world: World) -> None:
    ann, ben, cat = await team(world)
    url = await start(world, ann)
    first, second, *_ = await record_urls(ann, url)
    await vote(ann, second, "exclude")
    reply = (await vote(ann, first, "include")).json()
    before = await everything(world, ann, url, first)

    # The other person's vote makes a conflict. Nothing that Ann can ask for changes.
    assert "ann@" not in (await vote(ben, first, "exclude")).text
    assert await everything(world, ann, url, first) == before
    assert (await vote(ann, first, "include")).json() == reply
    # A vote that waits for a second one is as invisible as a conflict, also in the order of the queue.
    third = (await record_urls(ann, url))[2]
    await vote(ben, third, "include")
    assert await everything(world, ann, url, first) == before
    seen_by_ben = json.dumps(await everything(world, ben, url, first))
    assert "ann@example.com: " not in seen_by_ben and '"reviewer": "ann@example.com"' not in seen_by_ben

    # A third person sees that there is a conflict, but not who voted what.
    seen_by_cat = await everything(world, cat, url, second)
    assert [c["title"] for c in seen_by_cat["conflicts"]] == ["Garden clubs for older adults"]
    assert '"reviewer"' not in json.dumps(seen_by_cat) and ": exclude" not in seen_by_cat["export"]

    # A program could belong to anybody, so it gets no conflicts and no votes.
    program = await program_for(world, ann)
    for path in ("next", "conflicts"):
        assert (await program.get(f"{url}/{path}")).status_code == 403
    assert (await program.get(f"{url}/progress")).json()["conflicts_for_me"] == 0
    assert '"reviewer"' not in (await program.get(f"{url}/records")).text
    assert ": exclude" not in (await program.get(f"{url}/export.csv")).text

    # After the decision, everybody sees the votes.
    assert (await decide(cat, first, "include")).status_code == 200
    settled = (await ann.get(first)).json()["settled"]["abstract"]
    assert {v["reviewer"]: v["decision"] for v in settled["votes"]} == {
        "ann@example.com": "include", "ben@example.com": "exclude"
    }
    assert settled["decided_by"] == "cat@example.com"
    assert "ben@example.com: exclude" in (await ann.get(f"{url}/export.csv")).text


async def test_full_text_votes_are_blind_too(world: World) -> None:
    ann, ben, cat = await team(world)
    url = await start(world, ann)
    [first, *_] = await record_urls(ann, url)
    await vote(ann, first, "include")
    await vote(ben, first, "include")
    await vote(ann, first, "exclude", "fulltext", "Wrong design")
    before = await everything(world, ann, url, first)
    await vote(ben, first, "exclude", "fulltext", "Wrong people")
    assert await everything(world, ann, url, first) == before
    [conflict] = (await cat.get(f"{url}/conflicts")).json()
    assert conflict["stage"] == "fulltext" and "Wrong" not in json.dumps(conflict)
    settled = await decide(cat, first, "exclude", stage="fulltext", reason="Wrong design")
    assert len(settled.json()["settled"]["fulltext"]["votes"]) == 2
    progress = (await ann.get(f"{url}/progress")).json()
    assert progress["prisma"]["exclusion_reasons"] == {"Wrong design": 1}


async def test_the_queries_themselves_hide_undecided_votes(world: World) -> None:
    ann, ben, _ = await team(world)
    url = await start(world, ann)
    [first, *_] = await records(ann, url)
    await vote(ben, f"{url}/records/{first['id']}", "exclude")
    me = (await ann.get("/api/v1/account/members")).json()
    user_id = next(m["user_id"] for m in me if m["email"] == "ann@example.com")
    async with world.services.database.transaction() as db:
        org = (await (await db.execute("SELECT id FROM organizations")).fetchone())["id"]
    async with world.services.database.transaction(org) as db:
        store, review_id = PostgresReviews(db, Viewer(org, user_id)), url.rsplit("/", 1)[1]
        [view, *_] = await store.records(review_id, RecordFilter.ALL, None, 10)
        assert view.my_votes == {} and view.settled == {}
        assert await store.labels(review_id) == {} and (await store.material(review_id)).labels == 0
        assert await store.vote_pairs(review_id, Stage.ABSTRACT) == {}


async def test_the_queue_never_repeats_and_learns(world: World) -> None:
    ann, ben, _ = await team(world)
    url = await start(world, ann)
    queue = (await ann.get(f"{url}/next")).json()
    assert queue["remaining"] == 4 and queue["order"] == "import order" and queue["is_ordering"]
    await world.work()
    queue = (await ann.get(f"{url}/next")).json()
    assert "similar words and meaning" in queue["order"] and not queue["is_ordering"]
    garden, steel, *_ = await record_urls(ann, url)
    await vote(ann, garden, "include")
    await vote(ann, steel, "exclude")
    await ann.get(f"{url}/next")
    await world.work()
    queue = (await ann.get(f"{url}/next")).json()
    assert "learned" in queue["order"] and queue["remaining"] == 2
    assert queue["record"]["title"] == "Indoor plants in care homes"
    assert (await ben.get(f"{url}/next")).json()["remaining"] == 4


async def test_votes_can_change_until_the_decision_and_a_third_is_refused(world: World) -> None:
    ann, ben, cat = await team(world)
    url = await start(world, ann)
    first, second, *_ = await record_urls(ann, url)
    await vote(ann, first, "include")
    await vote(ben, first, "exclude")
    assert (await vote(cat, first, "include")).status_code == 409
    assert (await decide(ann, first, "include")).status_code == 409  # Ann voted, so she cannot decide.
    changed = (await vote(ann, first, "exclude")).json()
    assert changed["settled"]["abstract"]["decision"] == "exclude" and len(changed["settled"]["abstract"]["votes"]) == 2
    assert (await vote(ann, first, "include")).status_code == 409
    assert (await decide(cat, first, "include", replaces="include")).status_code == 409
    corrected = (await decide(cat, first, "include", replaces="exclude")).json()["settled"]["abstract"]
    assert corrected["decision"] == "include" and corrected["decided_by"] == "cat@example.com"
    replies = await asyncio.gather(*(vote(who, second, "include") for who in (ann, ben, cat)))
    assert sorted(r.status_code for r in replies) == [200, 200, 409]


async def test_only_one_person_decides_a_conflict(world: World) -> None:
    ann, ben, cat = await team(world)
    url = await start(world, ann)
    [first, *_] = await record_urls(ann, url)
    await vote(ann, first, "include")
    await vote(ben, first, "exclude")
    replies = await asyncio.gather(decide(cat, first, "include"), decide(cat, first, "exclude"))
    assert sorted(r.status_code for r in replies) == [200, 409]


async def test_full_text_rules(world: World) -> None:
    ann, ben, _ = await team(world)
    url = await start(world, ann)
    [first, *_] = await record_urls(ann, url)
    assert (await vote(ann, first, "include", "fulltext")).status_code == 422
    assert (await ann.put(f"{first}/retrieved", json={"retrieved": False})).status_code == 422
    for who in (ann, ben):
        await vote(who, first, "maybe")
    assert [r["id"] for r in (await ann.get(f"{url}/fulltexts")).json()] == [first.rsplit("/", 1)[1]]
    assert (await vote(ann, first, "exclude", "fulltext")).status_code == 422  # A reason is needed.
    assert (await vote(ann, first, "maybe", "fulltext")).status_code == 422
    assert (await ann.put(f"{first}/retrieved", json={"retrieved": False})).json()["retrieved"] is False
    assert (await vote(ann, first, "include", "fulltext")).status_code == 422
    assert (await ann.get(f"{url}/progress")).json()["prisma"]["not_retrieved"] == 1
    await ann.put(f"{first}/retrieved", json={"retrieved": None})
    for who in (ann, ben):
        await vote(who, first, "include", "fulltext")
    assert (await ann.get(f"{url}/progress")).json()["prisma"]["included"] == 1
    assert (await ann.put(f"{first}/retrieved", json={"retrieved": False})).status_code == 409
    assert (await decide(ann, first, "exclude", replaces="include")).status_code == 409


async def test_a_second_file_brings_duplicates_that_can_be_restored(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    url = await start(world, client)
    done = await add_file(world, client, url, "title\nGARDEN CLUBS FOR OLDER ADULTS\nNew one\n,\n", "B")
    assert (done["status"], done["records"], done["duplicates"], done["skipped"]) == ("ready", 2, 1, 1)
    [copy] = (await client.get(f"{url}/records?show=duplicates")).json()
    assert copy["duplicate_of"] == 1 and copy["original_title"] == "Garden clubs for older adults"
    record = f"{url}/records/{copy['id']}"
    assert (await vote(client, record, "include")).status_code == 422
    assert (await client.delete(f"{record}/duplicate")).json()["duplicate_of"] is None
    assert (await client.delete(f"{record}/duplicate")).status_code == 409
    assert (await client.get(f"{url}/progress")).json()["prisma"]["by_source"] == {"A": 4, "B": 2}


async def test_recall_check(world: World) -> None:
    ann, ben, _ = await team(world)
    url = await start(world, ann)
    [first, *_] = await record_urls(ann, url)
    for who in (ann, ben):
        await vote(who, first, "include")
    started = await ann.post(f"{url}/check", json={"size": 2})
    assert started.status_code == 201 and started.json()["estimate"] is None
    assert (await ann.post(f"{url}/check", json={"size": 1})).status_code == 409
    for _ in range(2):
        queue = (await ann.get(f"{url}/next")).json()
        assert queue["is_check"]
        for who in (ann, ben):
            await vote(who, f"{url}/records/{queue['record']['id']}", "exclude")
    await add_file(world, ann, url, "title\nA later record\n")  # It is not a part of the check.
    for who in (ann, ben):
        await vote(who, (await record_urls(ann, url))[-1], "include")
    progress = (await ann.get(f"{url}/progress")).json()
    estimate = progress["check"]["estimate"]
    assert (estimate["found"], estimate["population"], estimate["recall"], estimate["recall_low"]) == (1, 3, 1, 0.5)
    assert progress["stages"]["abstract"] == {"double_reviewed": 4, "agreement": 1, "kappa": 1}


async def test_opinion_is_checked_and_a_person_decides(world: World) -> None:
    ann, ben, cat = await team(world)
    url = await start(world, ann)
    [first, *_] = await record_urls(ann, url)
    assert (await cat.post(f"{first}/opinion")).status_code == 409  # There is no conflict.
    await vote(ann, first, "include")
    await vote(ben, first, "exclude")
    world.model.answers = [answer("flowers cured everyone"), answer()]
    assert (await cat.post(f"{first}/opinion")).json()["status"] == "working"
    assert (await cat.post(f"{first}/opinion")).status_code == 409
    await world.work()
    [conflict] = (await cat.get(f"{url}/conflicts")).json()
    assert conflict["opinion"]["opinion"]["suggestion"] == "include"
    assert len(world.model.prompts) == 2 and "flowers cured everyone" in world.model.prompts[1]
    assert "ann@" not in world.model.prompts[0]
    assert (await ann.get(first)).json()["settled"] == {}
    await vote(ann, first, "maybe")  # The opinion was about the old votes.
    assert (await cat.get(f"{url}/conflicts")).json()[0]["opinion"] is None
    assert (await decide(cat, first, "exclude")).status_code == 200


async def test_without_ai_the_conflict_stays_open_for_people(world: World) -> None:
    ann, ben, cat = await team(world)
    url = await start(world, ann)
    [first, *_] = await record_urls(ann, url)
    await vote(ann, first, "include")
    await vote(ben, first, "exclude")
    for answers, message in (([], "not switched on"), ([Unavailable("The AI service is busy.")], "busy")):
        world.model.answers = list(answers)
        await cat.post(f"{first}/opinion")
        await world.work()
        [conflict] = (await cat.get(f"{url}/conflicts")).json()
        assert conflict["opinion"]["status"] == "failed" and message in conflict["opinion"]["error"]
    world.model.answers = [answer("flowers cured everyone")] * 2
    await cat.post(f"{first}/opinion")
    await world.work()
    [conflict] = (await cat.get(f"{url}/conflicts")).json()
    assert conflict["opinion"]["opinion"]["suggestion"] == "unclear"
    assert (await decide(cat, first, "include")).status_code == 200


async def test_search_by_words_and_then_by_meaning(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    url = await start(world, client)
    found = (await client.get(f"{url}/search?q=steel bridge")).json()
    assert found["meaning"] == "pending" and [h["record"]["number"] for h in found["hits"]] == [2]
    await world.work()
    found = (await client.get(f"{url}/search?q= steel  bridge")).json()
    assert found["meaning"] == "used" and found["not_indexed"] == 0 and len(found["hits"]) == 4
    assert found["hits"][0]["record"]["number"] == 2 and found["hits"][0]["matches_words"]


async def test_votes_stay_when_a_reviewer_leaves(world: World) -> None:
    ann, ben, _ = await team(world)
    url = await start(world, ann)
    [first, *_] = await record_urls(ann, url)
    await vote(ben, first, "include")
    await ben.get(f"{url}/next")
    await world.work()
    await remove_colleague(ann, "ben@example.com")
    assert (await vote(ann, first, "include")).json()["settled"]["abstract"]["decision"] == "include"


async def test_export_is_safe_to_open(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    url = await start(world, client, "title\n=HYPERLINK(1)\n")
    [row] = csv.DictReader(io.StringIO((await client.get(f"{url}/export.csv")).text))
    assert row["title"] == "'=HYPERLINK(1)" and row["abstract_decision"] == ""


async def test_the_example(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    review = (await client.post(f"{BASE}/reviews/example")).json()
    await world.work()
    prisma = (await client.get(f"{BASE}/reviews/{review['id']}/progress")).json()["prisma"]
    assert (prisma["identified"], prisma["duplicates"]) == (70, 10)


async def test_invalid_input(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    for changes in ({"include": []}, {"name": " "}, {"question": "a\x00"}, {"exclude": ["x"] * 31}):
        assert (await client.post(f"{BASE}/reviews", json=REVIEW | changes)).status_code == 422
    url = await start(world, client)
    for name, source in (("a.pdf", "A"), ("a.csv", " ")):
        reply = await client.post(f"{url}/imports", data={"source": source}, files={"file": (name, b"x")})
        assert reply.status_code == 422
    failed = await add_file(world, client, url, "a,b\n1,2\n")
    assert failed["status"] == "failed" and "'title' column" in failed["error"]
    assert (await client.get(f"{url}/search?q= ")).status_code == 422
    assert (await client.post(f"{url}/check", json={"size": 0})).status_code == 422


async def test_plan_limit_and_paging(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    client = await world.sign_up("sam@example.com")
    monkeypatch.setitem(PLANS, "free", PLANS["free"].__class__(**{**vars(PLANS["free"]), "storage_items": 6}))
    url = await start(world, client)
    refused = await add_file(world, client, url, "title\na\nb\nc\n")
    assert refused["status"] == "failed" and "room for 2 more" in refused["error"]
    assert (await add_file(world, client, url, "title\na\nb\n"))["status"] == "ready"
    full = await client.post(f"{url}/imports", data={"source": "A"}, files={"file": ("a.csv", b"title\nd\n")})
    assert full.status_code == 402
    first = (await client.get(f"{url}/records?limit=4")).json()
    rest = (await client.get(f"{url}/records?limit=4&after={first[-1]['id']}")).json()
    assert [r["number"] for r in first + rest] == [1, 2, 3, 4, 5, 6]
    assert len((await client.get(f"{url}/imports?limit=2")).json()) == 2


async def test_other_customers_see_nothing(world: World) -> None:
    ann, bob = await world.sign_up("ann@example.com"), await world.sign_up("bob@example.com")
    url = await start(world, ann)
    [first, *_] = await record_urls(ann, url)
    paths = ("", "/imports", "/records", "/search?q=x", "/next", "/conflicts", "/fulltexts", "/progress", "/export.csv")
    replies = [await bob.get(url + path) for path in paths] + [
        await bob.get(first), await vote(bob, first, "include"), await decide(bob, first, "include"),
        await bob.post(f"{first}/opinion"), await bob.put(f"{first}/retrieved", json={"retrieved": True}),
        await bob.delete(f"{first}/duplicate"), await bob.post(f"{url}/check", json={"size": 1}),
        await bob.post(f"{url}/imports", data={"source": "A"}, files={"file": ("a.csv", b"title\nd\n")}),
        await bob.delete(url),
    ]
    assert [r.status_code for r in replies] == [404] * len(replies)
    assert (await bob.get(f"{BASE}/reviews")).json() == []


async def test_the_database_itself_separates_customers_and_deletes_everything(world: World) -> None:
    ann, ben, cat = await team(world)
    url = await start(world, ann)
    [first, *_] = await record_urls(ann, url)
    await vote(ann, first, "include")
    await vote(ben, first, "exclude")
    await cat.post(f"{first}/opinion")
    await ann.get(f"{url}/next")
    await ann.get(f"{url}/search?q=x")
    await ann.post(f"{url}/check", json={"size": 1})
    async with world.services.database.transaction() as db:
        org = (await (await db.execute("SELECT id FROM organizations")).fetchone())["id"]

    async def rows(scope: Any) -> list[int]:
        async with world.services.database.transaction(scope) as db:
            return [(await (await db.execute(
                f"SELECT count(*) AS n FROM systematic_review_screener_{t}"
            )).fetchone())["n"] for t in TABLES]

    assert await rows(None) == [0] * len(TABLES) and await rows(org) == [1, 1, 4, 2, 1, 1, 1, 1]
    assert (await ann.delete(url)).status_code == 204
    assert await rows(org) == [0] * 7 + [1]  # A search text belongs to the organization, not to a review.
