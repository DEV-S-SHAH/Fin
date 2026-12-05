"""Chunk embeddings for ``NarrativeChunk.embedding``.

The default :class:`HashingEmbedder` is deterministic, offline and model-free:
it hashes word unigrams and bigrams into a fixed-width vector with signed
counts and L2-normalises it. That keeps SEC ingestion zero-LLM (AGENTS.md
section 2) and makes a reload reproduce the same vectors, which idempotent
loading needs. It is lexical, not semantic: "revenue" and "sales" are
unrelated to it. A model-backed embedder can replace it by satisfying the
:class:`Embedder` protocol; its ``dim`` must equal ``config.EMBEDDING_DIM``,
because the column width is fixed in the DDL.
"""

from __future__ import annotations

import hashlib
import math
import re
from typing import Protocol, Sequence

from .config import EMBEDDING_DIM

__all__ = ["Embedder", "HashingEmbedder", "default_embedder"]

_WORD = re.compile(r"[a-z0-9][a-z0-9'.\-]*")


class Embedder(Protocol):
    dim: int

    def embed(self, text: str) -> list[float]: ...


class HashingEmbedder:
    """Signed feature hashing over unigrams and bigrams."""

    def __init__(self, dim: int = EMBEDDING_DIM) -> None:
        if dim < 8:
            raise ValueError("embedding dimension must be at least 8")
        self.dim = dim

    def embed(self, text: str) -> list[float]:
        words = _WORD.findall(text.lower())
        vector = [0.0] * self.dim
        for feature in (*words, *(f"{a} {b}" for a, b in zip(words, words[1:]))):
            digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
            bucket = int.from_bytes(digest[:4], "big") % self.dim
            vector[bucket] += 1.0 if digest[4] & 1 else -1.0
        norm = math.sqrt(sum(v * v for v in vector))
        if norm == 0.0:
            # No usable words (empty or symbols only). A fixed unit vector keeps
            # the cosine index well defined; such a chunk matches nothing in
            # particular, which is the honest answer.
            vector[0] = 1.0
            return vector
        return [v / norm for v in vector]

    def embed_many(self, texts: Sequence[str]) -> list[list[float]]:
        return [self.embed(t) for t in texts]


def default_embedder() -> Embedder:
    return HashingEmbedder(EMBEDDING_DIM)
