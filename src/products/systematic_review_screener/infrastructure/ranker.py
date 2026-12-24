"""Runs the ranking program in a child process with limits on time and memory."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping, Sequence
from pathlib import Path

from foundation.infrastructure.children import run_child
from products.systematic_review_screener.application.ports import Order

CHILD = Path(__file__).with_name("ranking_child.py")
SECONDS = 120
MEMORY_MB = 1000  # as in the program
NO_MEMORY = 3  # as in the program
ONE_THREAD = {"OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1"}


class ChildProcessRanker:
    def __init__(self, seconds: float = SECONDS):
        self._seconds = seconds

    async def rank(self, documents: Sequence[str], labels: Mapping[int, bool], question: str) -> Order | None:
        lesson = {"documents": documents, "labels": list(labels.items()), "question": question}
        data = await asyncio.to_thread(lambda: json.dumps(lesson).encode())
        ended = await run_child(CHILD, data=data, seconds=self._seconds, memory_mb=MEMORY_MB, env=ONE_THREAD)
        if ended.code is None or ended.killed or ended.code == NO_MEMORY:
            return None
        if ended.code:
            raise RuntimeError("The ranking program failed.")
        return Order(**json.loads(ended.output))
