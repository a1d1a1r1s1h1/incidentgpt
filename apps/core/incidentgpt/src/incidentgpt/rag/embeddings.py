"""Embedding providers.

Same seam as LLMProvider: retrieval talks to this protocol, so the
vectoriser can be swapped without touching the retrieval logic.

The default is a hashing vectoriser, chosen because it costs nothing
to run and adds no dependencies. It is honest to say what it is: token
hashing into a fixed-dimension space captures lexical overlap, not
semantics. It will match "OOMKilled" to a runbook that says OOMKilled
and miss one that only says "out of memory". For a five-runbook corpus
whose retrieval is additionally filtered by failure category that is
adequate, and it keeps the whole pipeline runnable with no paid API
and no multi-gigabyte model download. Swapping in a neural embedder is
a new class implementing this protocol -- the stored dimension is the
only thing that has to change with it.
"""
from __future__ import annotations

import hashlib
import math
import re
from typing import Protocol

EMBEDDING_DIMENSIONS = 256
_TOKEN = re.compile(r"[a-z0-9_]+")


class EmbeddingProvider(Protocol):
    name: str
    dimensions: int

    def embed(self, text: str) -> list[float]: ...


def tokenize(text: str) -> list[str]:
    words = _TOKEN.findall(text.lower())
    # Bigrams keep a little word-order signal, which matters for
    # phrases like "without errors" that inverted would mean the opposite.
    bigrams = [f"{a}_{b}" for a, b in zip(words, words[1:])]
    return words + bigrams


class HashingEmbedder:
    """Deterministic, dependency-free, and free to run."""

    name = "hashing-v1"

    def __init__(self, dimensions: int = EMBEDDING_DIMENSIONS) -> None:
        self.dimensions = dimensions

    def embed(self, text: str) -> list[float]:
        vector = [0.0] * self.dimensions
        for token in tokenize(text):
            digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
            bucket = int.from_bytes(digest[:4], "big") % self.dimensions
            # Signed contribution so distinct tokens landing in the same
            # bucket tend to cancel rather than always reinforce.
            sign = 1.0 if digest[4] % 2 == 0 else -1.0
            vector[bucket] += sign
        return l2_normalize(vector)


def l2_normalize(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(value * value for value in vector))
    if norm == 0:
        return vector
    return [value / norm for value in vector]


def cosine_similarity(left: list[float], right: list[float]) -> float:
    return sum(a * b for a, b in zip(left, right))


def vector_literal(vector: list[float]) -> str:
    """pgvector's text form of a vector. Nine significant digits round-trip a float32, which is what the
    `vector` type stores, so nothing is lost on the way in. (rag cannot borrow the memory module's helper:
    memory imports rag.)"""
    return "[" + ",".join(format(value, ".9g") for value in vector) + "]"
