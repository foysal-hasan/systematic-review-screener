"""Runs as a separate program: reads texts and decisions as JSON from standard input and writes an order.

It imports nothing from this service, so scikit-learn is never loaded into the API or the worker, and a ranking
that takes too long or too much memory can be stopped."""

from __future__ import annotations

import json
import re
import resource
import sys
from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression

MEMORY = 1024 * 1024 * 1024
NO_MEMORY = 3  # exit code
MAX_FEATURES = 200_000
WORD = re.compile(r"[a-z][a-z0-9]+")
ENDING = re.compile(r"(?:ies|ing|ed|es|s)$")
STOP = frozenset(
    ("a an and are as at be been but by for from had has have in is it its of on or that the their there these this "
     "those to was were which with we our than then they not no may can will also using used use between among").split()
)


def stems(text: str) -> list[str]:
    words = [w for w in WORD.findall(text.lower()) if w not in STOP]
    return [ENDING.sub("", w) if len(w) > 5 else w for w in words]


class Index:
    """TF-IDF vectors for a fixed set of documents."""

    def __init__(self, documents: Sequence[str]):
        # Terms seen once cannot generalise, so large collections drop them to save memory.
        self._vectorizer = TfidfVectorizer(
            tokenizer=stems, token_pattern=None, lowercase=False, ngram_range=(1, 2), sublinear_tf=True,
            dtype=np.float32, max_features=MAX_FEATURES, min_df=1 if len(documents) < 200 else 2,
        )
        try:
            self._vectors = self._vectorizer.fit_transform(documents).tocsr()
        except ValueError:  # No document has a usable word.
            self._vectors = None

    def by_words(self, query: str) -> list[int]:
        """Positions with any similarity to the query, best first."""
        if self._vectors is None:
            return []
        scores = (self._vectors @ self._vectorizer.transform([query]).T).toarray().ravel()
        return [int(i) for i in np.argsort(-scores, kind="stable") if scores[i] > 0]

    def by_labels(self, labels: Mapping[int, bool]) -> list[int] | None:
        """Every position, most likely relevant first. None with only one kind of label."""
        if self._vectors is None or len(set(labels.values())) < 2:
            return None
        # Relevant records are rare, so both classes get the same total weight.
        model = LogisticRegression(alpha=0.1, max_iter=1000, class_weight="balanced")
        model.fit(self._vectors[list(labels)], list(labels.values()))
        return [int(i) for i in np.argsort(-model.decision_function(self._vectors), kind="stable")]


def rank(lesson: dict[str, Any]) -> dict[str, Any]:
    index = Index(lesson["documents"])
    learned = index.by_labels({int(i): label for i, label in lesson["labels"]})
    return {"learned": learned, "words": [] if learned else index.by_words(lesson["question"])}


def main() -> None:
    if sys.platform == "linux":  # macOS does not support this limit.
        resource.setrlimit(resource.RLIMIT_AS, (MEMORY, MEMORY))
    try:
        result = rank(json.load(sys.stdin))
    except MemoryError:
        sys.exit(NO_MEMORY)
    json.dump(result, sys.stdout)


if __name__ == "__main__":
    main()
