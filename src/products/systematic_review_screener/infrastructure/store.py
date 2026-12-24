"""Reviews in Postgres. Every query names the organization.

Votes are read in four places only: the viewer's own (`MINE`), those of decided stages (`OPEN_VOTES`, and the pairs
for the agreement), and all votes of one record right after a vote, for the rules in `Screening.vote`."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from uuid import UUID

from pgvector import Vector
from psycopg.types.json import Jsonb

from foundation.domain.files import Cell
from foundation.infrastructure.database import Connection, Database, Row
from foundation.infrastructure.jobs import PostgresJobs
from foundation.infrastructure.organization_store import OrganizationStore
from products.systematic_review_screener.application.ports import (
    Check,
    Conflict,
    Document,
    OpinionState,
    RecordFilter,
    Viewer,
)
from products.systematic_review_screener.domain.duplicates import Known
from products.systematic_review_screener.domain.opinion import Opinion
from products.systematic_review_screener.domain.outcomes import Group
from products.systematic_review_screener.domain.parsing import NewRecord, Parsed
from products.systematic_review_screener.domain.ranking import Material, Method, Ranking
from products.systematic_review_screener.domain.reviews import (
    Card,
    Choice,
    Criterion,
    Decision,
    Import,
    RecordState,
    RecordView,
    Review,
    ReviewInfo,
    Settled,
    Stage,
    Vote,
    WorkStatus,
)

T = "systematic_review_screener"
CARD = "r.id, r.number, r.title, r.abstract, r.authors, r.year, r.doi, r.source"
VOTE = "jsonb_build_object('stage', v.stage, 'reviewer', v.reviewer, 'decision', v.decision, 'reason', v.reason)"
OF_RECORD = f"FROM {T}_votes v WHERE v.org_id = %(org)s AND v.record_id = r.id"
MINE = f"(SELECT jsonb_agg({VOTE}) {OF_RECORD} AND v.user_id = %(me)s)"
IS_DECIDED = """((v.stage = 'abstract' AND r.abstract_decision IS NOT NULL)
    OR (v.stage = 'fulltext' AND r.fulltext_decision IS NOT NULL))"""
OPEN_VOTES = f"(SELECT jsonb_agg({VOTE} ORDER BY v.voted_at) {OF_RECORD} AND {IS_DECIDED})"
VIEWS = f"""SELECT {CARD}, r.duplicate_of, r.retrieved, (SELECT o.title FROM {T}_records o
            WHERE o.org_id = %(org)s AND o.review_id = r.review_id AND o.number = r.duplicate_of) AS original_title,
        {MINE} AS mine, {OPEN_VOTES} AS open_votes,
        r.abstract_decision, r.abstract_reason, r.abstract_decided_by,
        r.fulltext_decision, r.fulltext_reason, r.fulltext_decided_by
    FROM {T}_records r WHERE r.org_id = %(org)s"""  # noqa: S608
OF_REVIEW = "r.org_id = %(org)s AND r.review_id = %(review)s"
UNIQUE = f"{OF_REVIEW} AND r.duplicate_of IS NULL"
NOT_VOTED = f"NOT EXISTS (SELECT {OF_RECORD} AND v.stage = '{{stage}}' AND v.user_id = %(me)s)"
MY_CONFLICTS = f"""{UNIQUE} AND %(me)s::uuid IS NOT NULL AND (
    (r.abstract_votes >= 2 AND r.abstract_decision IS NULL AND {NOT_VOTED.format(stage='abstract')})
    OR (r.abstract_decision = 'include' AND r.retrieved IS NOT FALSE AND r.fulltext_votes >= 2
        AND r.fulltext_decision IS NULL AND {NOT_VOTED.format(stage='fulltext')}))"""
MY_LABELS = f"""FROM {T}_records r LEFT JOIN {T}_votes v ON v.org_id = %(org)s AND v.record_id = r.id
        AND v.stage = 'abstract' AND v.user_id = %(me)s
    WHERE {UNIQUE}"""
FILTERS = {
    RecordFilter.ALL: "true",
    RecordFilter.UNDECIDED: "r.duplicate_of IS NULL AND r.abstract_decision IS NULL",
    RecordFilter.INCLUDED: "r.duplicate_of IS NULL AND r.abstract_decision = 'include'",
    RecordFilter.EXCLUDED: "r.duplicate_of IS NULL AND r.abstract_decision = 'exclude'",
    RecordFilter.DUPLICATES: "r.duplicate_of IS NOT NULL",
}
IMPORT = "id, filename, source, status, error, records, duplicates, skipped, shortened, created_by, created_at"


class PostgresReviews(OrganizationStore):
    def __init__(self, connection: Connection, viewer: Viewer):
        super().__init__(connection, viewer.org_id)
        self._viewer = viewer

    async def _views(self, condition: str, **values: object) -> list[RecordView]:
        return [_view(r) for r in await self._all(f"{VIEWS} AND {condition}", me=self._viewer.user_id, **values)]

    async def _added(self, sql: str, **values: object) -> UUID:
        row = await self._one(f"{sql} RETURNING id", **values)
        assert row is not None  # noqa: S101
        return row["id"]

    # Reviews
    async def lock(self) -> None:
        await self._one(f"SELECT pg_advisory_xact_lock(hashtextextended('{T}:' || %(org)s::text, 0))")

    async def count_records(self) -> int:
        row = await self._one(f"SELECT count(*) AS n FROM {T}_records WHERE org_id = %(org)s")  # noqa: S608
        return row["n"] if row else 0

    async def add_review(self, name: str, question: str, criteria: Sequence[Criterion], actor: str) -> UUID:
        return await self._added(
            f"""INSERT INTO {T}_reviews (org_id, name, question, criteria, created_by)
                VALUES (%(org)s, %(name)s, %(question)s, %(criteria)s, %(actor)s)""",  # noqa: S608
            name=name, question=question, criteria=Jsonb([asdict(c) for c in criteria]), actor=actor,
        )

    async def review(self, review_id: UUID) -> Review | None:
        row = await self._one(
            f"""SELECT id, name, question, criteria, created_by, created_at, (SELECT count(*) FROM {T}_records
                    WHERE org_id = %(org)s AND review_id = v.id) AS records
                FROM {T}_reviews v WHERE org_id = %(org)s AND id = %(id)s""",  # noqa: S608
            id=review_id,
        )
        if row is None:
            return None
        values: Row = row | {"criteria": [Criterion(**c) for c in row["criteria"]]}
        return Review(**values)

    async def lock_review(self, review_id: UUID) -> None:
        await self._one(
            f"SELECT id FROM {T}_reviews WHERE org_id = %(org)s AND id = %(id)s FOR UPDATE", id=review_id  # noqa: S608
        )

    async def reviews(self, before: UUID | None, limit: int) -> list[ReviewInfo]:
        older = " AND id < %(before)s" if before else ""
        rows = await self._all(
            f"""SELECT id, name, question, created_by, created_at, (SELECT count(*) FROM {T}_records
                    WHERE org_id = %(org)s AND review_id = v.id) AS records
                FROM {T}_reviews v WHERE org_id = %(org)s{older} ORDER BY id DESC LIMIT %(limit)s""",  # noqa: S608
            before=before, limit=limit,
        )
        return [ReviewInfo(**r) for r in rows]

    async def delete_review(self, review_id: UUID) -> bool:
        return await self._changed(
            f"DELETE FROM {T}_reviews WHERE org_id = %(org)s AND id = %(id)s", id=review_id  # noqa: S608
        )

    # Imports
    async def add_import(self, review_id: UUID, filename: str, source: str, content: bytes, actor: str) -> UUID:
        return await self._added(
            f"""INSERT INTO {T}_imports (org_id, review_id, filename, source, content, created_by)
                VALUES (%(org)s, %(review)s, %(filename)s, %(source)s, %(content)s, %(actor)s)""",  # noqa: S608
            review=review_id, filename=filename, source=source, content=content, actor=actor,
        )

    async def import_content(self, import_id: UUID) -> tuple[Import, UUID, bytes] | None:
        row = await self._one(
            f"""SELECT {IMPORT}, review_id, content FROM {T}_imports
                WHERE org_id = %(org)s AND id = %(id)s AND status = 'working'""",  # noqa: S608
            id=import_id,
        )
        if row is None:
            return None
        review_id, content = row.pop("review_id"), row.pop("content")
        return _import(row), review_id, content

    async def imports(self, review_id: UUID, before: UUID | None, limit: int) -> list[Import]:
        older = " AND id < %(before)s" if before else ""
        rows = await self._all(
            f"""SELECT {IMPORT} FROM {T}_imports WHERE org_id = %(org)s AND review_id = %(review)s{older}
                ORDER BY id DESC LIMIT %(limit)s""",  # noqa: S608
            review=review_id, before=before, limit=limit,
        )
        return [_import(r) for r in rows]

    async def known(self, review_id: UUID) -> tuple[list[Known], int]:
        rows = await self._all(
            f"SELECT r.number, r.title, r.year, r.doi FROM {T}_records r WHERE {UNIQUE} ORDER BY r.number",  # noqa: S608
            review=review_id,
        )
        last = await self._one(
            f"SELECT coalesce(max(r.number), 0) AS n FROM {T}_records r WHERE {OF_REVIEW}", review=review_id  # noqa: S608
        )
        return [Known(**r) for r in rows], last["n"] if last else 0

    async def add_records(
        self, review_id: UUID, source: str, records: Mapping[int, NewRecord], duplicates: Mapping[int, int]
    ) -> None:
        columns = {name: [getattr(r, name) for r in records.values()]
                   for name in ("title", "abstract", "authors", "year", "doi")}
        await self._changed(
            f"""INSERT INTO {T}_records
                    (org_id, review_id, source, number, title, abstract, authors, year, doi, duplicate_of)
                SELECT %(org)s, %(review)s, %(source)s, * FROM unnest(%(number)s::int[], %(title)s::text[],
                    %(abstract)s::text[], %(authors)s::text[], %(year)s::text[], %(doi)s::text[],
                    %(duplicate)s::int[])""",  # noqa: S608
            review=review_id, source=source, number=list(records), duplicate=[duplicates.get(n) for n in records],
            **columns,
        )

    async def finish_import(self, import_id: UUID, parsed: Parsed, duplicates: int) -> bool:
        return await self._changed(
            f"""UPDATE {T}_imports SET status = 'ready', content = NULL, records = %(records)s,
                    duplicates = %(duplicates)s, skipped = %(skipped)s, shortened = %(shortened)s
                WHERE org_id = %(org)s AND id = %(id)s AND status = 'working'""",  # noqa: S608
            id=import_id, records=len(parsed.records), duplicates=duplicates, skipped=parsed.skipped,
            shortened=parsed.shortened,
        )

    async def fail_import(self, import_id: UUID, error: str) -> None:
        await self._changed(
            f"""UPDATE {T}_imports SET status = 'failed', content = NULL, error = %(error)s
                WHERE org_id = %(org)s AND id = %(id)s AND status = 'working'""",  # noqa: S608
            id=import_id, error=error,
        )

    # Records
    async def records(
        self, review_id: UUID, show: RecordFilter, after: UUID | None, limit: int
    ) -> list[RecordView]:
        later = " AND r.id > %(after)s" if after else ""
        return await self._views(
            f"r.review_id = %(review)s AND {FILTERS[show]}{later} ORDER BY r.id LIMIT %(limit)s",
            review=review_id, after=after, limit=limit,
        )

    async def record(self, review_id: UUID, record_id: UUID) -> RecordView | None:
        found = await self._views("r.review_id = %(review)s AND r.id = %(id)s", review=review_id, id=record_id)
        return found[0] if found else None

    async def views(self, record_ids: Sequence[UUID]) -> dict[UUID, RecordView]:
        return {v.id: v for v in await self._views("r.id = ANY(%(ids)s)", ids=list(record_ids))}

    async def not_duplicate(self, review_id: UUID, record_id: UUID) -> bool:
        return await self._changed(
            f"""UPDATE {T}_records r SET duplicate_of = NULL
                WHERE {OF_REVIEW} AND r.id = %(id)s AND r.duplicate_of IS NOT NULL""",  # noqa: S608
            review=review_id, id=record_id,
        )

    async def set_retrieved(self, record_id: UUID, retrieved: bool | None) -> None:
        await self._changed(
            f"UPDATE {T}_records SET retrieved = %(retrieved)s WHERE org_id = %(org)s AND id = %(id)s",  # noqa: S608
            id=record_id, retrieved=retrieved,
        )

    # Votes and decisions
    async def lock_record(self, review_id: UUID, record_id: UUID) -> RecordState | None:
        r = await self._one(
            f"""SELECT r.id, r.duplicate_of, r.retrieved, r.abstract_decision, r.fulltext_decision, r.abstract_votes,
                    r.fulltext_votes FROM {T}_records r WHERE {OF_REVIEW} AND r.id = %(id)s FOR UPDATE""",  # noqa: S608
            review=review_id, id=record_id,
        )
        if r is None:
            return None
        # After the lock, so that it sees a vote that was saved while this waited.
        mine = {Stage(v["stage"]) for v in await self._all(
            f"""SELECT stage FROM {T}_votes
                WHERE org_id = %(org)s AND record_id = %(id)s AND user_id = %(me)s""",  # noqa: S608
            id=record_id, me=self._viewer.user_id,
        )}
        return RecordState(
            id=r["id"], is_duplicate=r["duplicate_of"] is not None, retrieved=r["retrieved"],
            decisions={s: Decision(r[f"{s}_decision"]) if r[f"{s}_decision"] else None for s in Stage},
            votes={s: r[f"{s}_votes"] for s in Stage}, has_my_vote={s: s in mine for s in Stage},
        )

    async def save_vote(self, record_id: UUID, stage: Stage, choice: Choice, reason: str) -> list[Vote]:
        await self._changed(
            f"""INSERT INTO {T}_votes (org_id, record_id, stage, user_id, reviewer, decision, reason)
                VALUES (%(org)s, %(id)s, %(stage)s, %(me)s, %(reviewer)s, %(decision)s, %(reason)s)
                ON CONFLICT (record_id, stage, user_id) DO UPDATE
                SET decision = excluded.decision, reason = excluded.reason, voted_at = now()""",  # noqa: S608
            id=record_id, stage=stage.value, me=self._viewer.user_id, reviewer=self._viewer.name,
            decision=choice.value, reason=reason,
        )
        votes = await self._all(
            f"""SELECT stage, reviewer, decision, reason FROM {T}_votes
                WHERE org_id = %(org)s AND record_id = %(id)s AND stage = %(stage)s ORDER BY voted_at""",  # noqa: S608
            id=record_id, stage=stage.value,
        )
        await self._changed(
            f"UPDATE {T}_records SET {stage}_votes = %(n)s WHERE org_id = %(org)s AND id = %(id)s",  # noqa: S608
            id=record_id, n=len(votes),
        )
        return [_vote(v) for v in votes]

    async def settle(
        self, record_id: UUID, stage: Stage, decision: Decision, reason: str, decided_by: str | None
    ) -> None:
        await self._changed(
            f"""UPDATE {T}_records SET {stage}_decision = %(decision)s, {stage}_reason = %(reason)s,
                    {stage}_decided_by = %(by)s WHERE org_id = %(org)s AND id = %(id)s""",  # noqa: S608
            id=record_id, decision=decision.value, reason=reason, by=decided_by,
        )

    async def fulltexts(self, review_id: UUID, after: UUID | None, limit: int) -> list[RecordView]:
        return await self.records(review_id, RecordFilter.INCLUDED, after, limit)

    async def conflicts(self, review_id: UUID, after: UUID | None, limit: int) -> list[Conflict]:
        later = " AND r.id > %(after)s" if after else ""
        rows = await self._all(
            f"""SELECT {CARD}, CASE WHEN r.abstract_decision IS NULL THEN 'abstract' ELSE 'fulltext' END AS stage
                FROM {T}_records r WHERE {MY_CONFLICTS}{later} ORDER BY r.id LIMIT %(limit)s""",  # noqa: S608
            review=review_id, me=self._viewer.user_id, after=after, limit=limit,
        )
        return [Conflict(**_with(r, stage=Stage(r["stage"]))) for r in rows]

    async def count_conflicts(self, review_id: UUID) -> int:
        row = await self._one(
            f"SELECT count(*) AS n FROM {T}_records r WHERE {MY_CONFLICTS}",  # noqa: S608
            review=review_id, me=self._viewer.user_id,
        )
        return row["n"] if row else 0

    # Opinions
    async def start_opinion(self, record_id: UUID, actor: str) -> UUID | None:
        # A new id each time, so a job of an earlier opinion cannot write into this one.
        row = await self._one(
            f"""INSERT INTO {T}_opinions AS o (org_id, record_id, requested_by)
                VALUES (%(org)s, %(record)s, %(actor)s) ON CONFLICT (record_id) DO UPDATE
                SET id = uuidv7(), status = 'working', error = NULL, requested_by = excluded.requested_by
                WHERE o.status = 'failed' RETURNING id""",  # noqa: S608
            record=record_id, actor=actor,
        )
        return row["id"] if row else None

    async def opinion_task(self, opinion_id: UUID) -> tuple[UUID, Card] | None:
        row = await self._one(
            f"""SELECT r.review_id, {CARD} FROM {T}_opinions o
                JOIN {T}_records r ON r.id = o.record_id AND r.org_id = %(org)s
                WHERE o.org_id = %(org)s AND o.id = %(id)s AND o.status = 'working'""",  # noqa: S608
            id=opinion_id,
        )
        return (row.pop("review_id"), Card(**row)) if row else None

    async def opinions(self, record_ids: Sequence[UUID]) -> list[OpinionState]:
        rows = await self._all(
            f"""SELECT id, record_id, status, opinion, error FROM {T}_opinions
                WHERE org_id = %(org)s AND record_id = ANY(%(ids)s)""",  # noqa: S608
            ids=list(record_ids),
        )
        return [OpinionState(**_with(
            r, status=WorkStatus(r["status"]), opinion=Opinion.model_validate(r["opinion"]) if r["opinion"] else None
        )) for r in rows]

    async def save_opinion(self, opinion_id: UUID, opinion: Opinion | None, error: str | None) -> None:
        await self._changed(
            f"""UPDATE {T}_opinions SET status = %(status)s, opinion = %(opinion)s, error = %(error)s
                WHERE org_id = %(org)s AND id = %(id)s AND status = 'working'""",  # noqa: S608
            id=opinion_id, status="ready" if opinion else "failed", error=error,
            opinion=Jsonb(opinion.model_dump()) if opinion else None,
        )

    async def drop_opinion(self, record_id: UUID) -> None:
        await self._changed(
            f"DELETE FROM {T}_opinions WHERE org_id = %(org)s AND record_id = %(id)s", id=record_id  # noqa: S608
        )

    # The queue and its order
    async def open_abstracts(self, review_id: UUID) -> list[int]:
        rows = await self._all(
            f"""SELECT r.number FROM {T}_records r WHERE {UNIQUE} AND r.abstract_decision IS NULL
                AND r.abstract_votes < 2 AND {NOT_VOTED.format(stage='abstract')} ORDER BY r.number""",  # noqa: S608
            review=review_id, me=self._viewer.user_id,
        )
        return [r["number"] for r in rows]

    async def order(self, review_id: UUID) -> list[int]:
        row = await self._one(
            f"""SELECT numbers FROM {T}_rankings
                WHERE org_id = %(org)s AND review_id = %(review)s AND user_id = %(me)s""",  # noqa: S608
            review=review_id, me=self._viewer.user_id,
        )
        return row["numbers"] if row else []

    async def card(self, review_id: UUID, number: int) -> Card | None:
        row = await self._one(
            f"SELECT {CARD} FROM {T}_records r WHERE {OF_REVIEW} AND r.number = %(number)s",  # noqa: S608
            review=review_id, number=number,
        )
        return Card(**row) if row else None

    async def material(self, review_id: UUID) -> Material:
        row = await self._one(
            f"""SELECT count(*) AS records, count(r.embedding) AS embedded,
                    count(coalesce(r.abstract_decision, v.decision)) AS labels {MY_LABELS}""",
            review=review_id, me=self._viewer.user_id,
        )
        return Material(**row) if row else Material(0, 0, 0)

    async def labels(self, review_id: UUID) -> dict[int, bool]:
        rows = await self._all(
            f"""SELECT r.number, coalesce(r.abstract_decision, v.decision) <> 'exclude' AS relevant {MY_LABELS}
                AND coalesce(r.abstract_decision, v.decision) IS NOT NULL""",
            review=review_id, me=self._viewer.user_id,
        )
        return {r["number"]: r["relevant"] for r in rows}

    async def ranking(self, review_id: UUID) -> Ranking | None:
        row = await self._one(
            f"""SELECT status, method, records, embedded, labels FROM {T}_rankings
                WHERE org_id = %(org)s AND review_id = %(review)s AND user_id = %(me)s""",  # noqa: S608
            review=review_id, me=self._viewer.user_id,
        )
        if row is None:
            return None
        made_from = Material(row["records"], row["embedded"], row["labels"])
        return Ranking(WorkStatus(row["status"]), made_from, Method(row["method"]))

    async def start_ranking(self, review_id: UUID, material: Material) -> int | None:
        row = await self._one(
            f"""INSERT INTO {T}_rankings AS k (org_id, review_id, user_id, records, embedded, labels)
                VALUES (%(org)s, %(review)s, %(me)s, %(records)s, %(embedded)s, %(labels)s)
                ON CONFLICT (review_id, user_id) DO UPDATE SET status = 'working', run = k.run + 1,
                    records = excluded.records, embedded = excluded.embedded, labels = excluded.labels
                WHERE k.status <> 'working' RETURNING run""",  # noqa: S608
            review=review_id, me=self._viewer.user_id, **asdict(material),
        )
        return row["run"] if row else None

    async def documents(self, review_id: UUID) -> list[Document]:
        rows = await self._all(
            f"SELECT r.number, r.title, r.abstract FROM {T}_records r WHERE {UNIQUE} ORDER BY r.number",  # noqa: S608
            review=review_id,
        )
        return [Document(**r) for r in rows]

    async def nearest(self, review_id: UUID, vector: list[float]) -> list[int]:
        rows = await self._all(
            f"""SELECT r.number FROM {T}_records r WHERE {UNIQUE} AND r.embedding IS NOT NULL
                ORDER BY r.embedding <=> %(vector)s, r.number""",  # noqa: S608
            review=review_id, vector=Vector(vector),
        )
        return [r["number"] for r in rows]

    async def save_ranking(self, review_id: UUID, run: int, method: Method, numbers: Sequence[int] | None) -> None:
        result = "status = 'failed'" if numbers is None else (
            "status = 'ready', method = %(method)s, numbers = %(numbers)s"
        )
        await self._changed(
            f"""UPDATE {T}_rankings SET {result} WHERE org_id = %(org)s AND review_id = %(review)s
                AND user_id = %(me)s AND run = %(run)s AND status = 'working'""",  # noqa: S608
            review=review_id, me=self._viewer.user_id, run=run, method=method.value, numbers=list(numbers or ()),
        )

    # Meaning and search
    async def without_embedding(self, review_id: UUID, limit: int) -> dict[UUID, str]:
        rows = await self._all(
            f"""SELECT r.id, r.title || E'\\n' || r.abstract AS text FROM {T}_records r
                WHERE {UNIQUE} AND r.embedding IS NULL ORDER BY r.id LIMIT %(limit)s""",  # noqa: S608
            review=review_id, limit=limit,
        )
        return {r["id"]: r["text"] for r in rows}

    async def save_embeddings(self, vectors: Mapping[UUID, list[float]]) -> None:
        await self._db.cursor().executemany(
            f"UPDATE {T}_records SET embedding = %s WHERE org_id = %s AND id = %s",  # noqa: S608
            [(Vector(vector), self._org, record_id) for record_id, vector in vectors.items()],
        )

    async def query_vector(self, text: str) -> list[float] | None:
        row = await self._one(
            f"SELECT embedding FROM {T}_queries WHERE org_id = %(org)s AND text = %(text)s", text=text  # noqa: S608
        )
        return row["embedding"].to_list() if row and row["embedding"] is not None else None

    async def want_query_vector(self, text: str) -> bool:
        await self._changed(
            f"DELETE FROM {T}_queries WHERE org_id = %(org)s AND used_at < now() - interval '7 days'"  # noqa: S608
        )
        return await self._changed(
            f"""INSERT INTO {T}_queries AS q (org_id, text) VALUES (%(org)s, %(text)s)
                ON CONFLICT (org_id, text) DO UPDATE SET used_at = now()
                WHERE q.embedding IS NULL AND q.used_at < now() - interval '1 minute'""",  # noqa: S608
            text=text,
        )

    async def save_query_vector(self, text: str, vector: list[float]) -> None:
        await self._changed(
            f"UPDATE {T}_queries SET embedding = %(vector)s WHERE org_id = %(org)s AND text = %(text)s",  # noqa: S608
            text=text, vector=Vector(vector),
        )

    async def matching_words(self, review_id: UUID, text: str, limit: int) -> list[UUID]:
        """Any of the words is enough. Records with more of them come first."""
        rows = await self._all(
            f"""SELECT r.id FROM {T}_records r,
                    (SELECT replace(plainto_tsquery('english', %(text)s)::text, '&', '|')::tsquery AS any_word) q
                WHERE {UNIQUE} AND r.words @@ q.any_word
                ORDER BY ts_rank(r.words, q.any_word) DESC, r.id LIMIT %(limit)s""",  # noqa: S608
            review=review_id, text=text, limit=limit,
        )
        return [r["id"] for r in rows]

    async def similar(self, review_id: UUID, vector: list[float], limit: int) -> dict[UUID, float]:
        rows = await self._all(
            f"""SELECT r.id, 1 - (r.embedding <=> %(vector)s) AS similarity FROM {T}_records r
                WHERE {UNIQUE} AND r.embedding IS NOT NULL
                ORDER BY r.embedding <=> %(vector)s LIMIT %(limit)s""",  # noqa: S608
            review=review_id, vector=Vector(vector), limit=limit,
        )
        return {r["id"]: round(r["similarity"], 3) for r in rows}

    # Reports
    async def groups(self, review_id: UUID) -> list[Group]:
        rows = await self._all(
            f"""SELECT r.source, r.duplicate_of IS NOT NULL AS is_duplicate, r.retrieved,
                    r.abstract_decision AS abstract, r.fulltext_decision AS fulltext, r.fulltext_reason AS reason,
                    count(*) AS count
                FROM {T}_records r WHERE {OF_REVIEW} GROUP BY 1, 2, 3, 4, 5, 6""",  # noqa: S608
            review=review_id,
        )
        return [Group(**_with(
            r, abstract=Decision(r["abstract"]) if r["abstract"] else None,
            fulltext=Decision(r["fulltext"]) if r["fulltext"] else None,
        )) for r in rows]

    async def vote_pairs(self, review_id: UUID, stage: Stage) -> dict[tuple[bool, bool], int]:
        rows = await self._all(
            f"""SELECT a.decision <> 'exclude' AS first, b.decision <> 'exclude' AS second, count(*) AS n
                FROM {T}_records r
                JOIN {T}_votes a ON a.org_id = %(org)s AND a.record_id = r.id AND a.stage = %(stage)s
                JOIN {T}_votes b ON b.org_id = %(org)s AND b.record_id = r.id AND b.stage = %(stage)s
                    AND a.user_id < b.user_id
                WHERE {UNIQUE} AND r.{stage}_decision IS NOT NULL GROUP BY 1, 2""",  # noqa: S608
            review=review_id, stage=stage.value,
        )
        return {(r["first"], r["second"]): r["n"] for r in rows}

    async def add_check(self, review_id: UUID, population: int, sample: Sequence[int], decided: Sequence[int]) -> None:
        await self._changed(
            f"""INSERT INTO {T}_checks (org_id, review_id, population, sample, decided, created_by)
                VALUES (%(org)s, %(review)s, %(population)s, %(sample)s, %(decided)s, %(actor)s)""",  # noqa: S608
            review=review_id, population=population, sample=list(sample), decided=list(decided),
            actor=self._viewer.name,
        )

    async def check(self, review_id: UUID) -> Check | None:
        row = await self._one(
            f"""WITH latest AS (SELECT * FROM {T}_checks WHERE org_id = %(org)s AND review_id = %(review)s
                    ORDER BY id DESC LIMIT 1),
                sampled AS (SELECT count(r.abstract_decision) AS done,
                        count(*) FILTER (WHERE r.abstract_decision = 'include') AS sample_relevant
                    FROM {T}_records r WHERE {OF_REVIEW} AND r.number IN (SELECT unnest(sample) FROM latest)),
                earlier AS (SELECT count(*) AS found_before FROM {T}_records r WHERE {OF_REVIEW}
                    AND r.abstract_decision = 'include' AND r.number IN (SELECT unnest(decided) FROM latest))
                SELECT created_at, population, sample, done, sample_relevant, found_before
                FROM latest, sampled, earlier""",  # noqa: S608
            review=review_id,
        )
        return Check(**row) if row else None

    async def by_decision(self, review_id: UUID) -> tuple[list[int], list[int]]:
        rows = await self._all(
            f"""SELECT r.number, r.abstract_decision IS NOT NULL AS decided FROM {T}_records r
                WHERE {UNIQUE} ORDER BY r.number""",  # noqa: S608
            review=review_id,
        )
        return [r["number"] for r in rows if not r["decided"]], [r["number"] for r in rows if r["decided"]]

    async def export(self, review_id: UUID) -> list[list[Cell]]:
        votes = f"""(SELECT string_agg(v.reviewer || ': ' || v.decision, '; ' ORDER BY v.voted_at) {OF_RECORD}
            AND v.stage = '{{stage}}' AND {IS_DECIDED})"""
        rows = await self._all(
            f"""SELECT r.number, r.source, r.title, r.authors, r.year, r.doi, r.duplicate_of,
                    r.abstract_decision, r.abstract_reason, r.abstract_decided_by,
                    {votes.format(stage='abstract')} AS abstract_open_votes,
                    CASE r.retrieved WHEN true THEN 'yes' WHEN false THEN 'no' END AS retrieved,
                    r.fulltext_decision, r.fulltext_reason, r.fulltext_decided_by,
                    {votes.format(stage='fulltext')} AS fulltext_open_votes
                FROM {T}_records r WHERE {OF_REVIEW} ORDER BY r.number""",  # noqa: S608
            review=review_id,
        )
        return [list(r.values()) for r in rows]


def _with(row: Row, **changes: object) -> Row:
    return row | changes


def _import(row: Row) -> Import:
    return Import(**_with(row, status=WorkStatus(row["status"])))


def _vote(values: Row) -> Vote:
    return Vote(values["reviewer"], Choice(values["decision"]), values["reason"])


def _view(row: Row) -> RecordView:
    card = {name: row[name] for name in ("id", "number", "title", "abstract", "authors", "year", "doi", "source")}
    settled = {}
    for stage in Stage:
        if row[f"{stage}_decision"]:
            votes = [_vote(v) for v in row["open_votes"] or () if v["stage"] == stage]
            decision = Decision(row[f"{stage}_decision"])
            settled[stage] = Settled(decision, row[f"{stage}_reason"], row[f"{stage}_decided_by"], votes)
    return RecordView(
        **card, duplicate_of=row["duplicate_of"], original_title=row["original_title"],
        retrieved=row["retrieved"], settled=settled, my_votes={Stage(v["stage"]): _vote(v) for v in row["mine"] or ()},
    )


@dataclass(frozen=True)
class ReviewSession:
    store: PostgresReviews
    jobs: PostgresJobs


class PostgresReviewUnits:
    def __init__(self, database: Database):
        self._database = database

    @asynccontextmanager
    async def __call__(self, viewer: Viewer) -> AsyncIterator[ReviewSession]:
        async with self._database.transaction(viewer.org_id) as connection:
            yield ReviewSession(PostgresReviews(connection, viewer), PostgresJobs(connection))
