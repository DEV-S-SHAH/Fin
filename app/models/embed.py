"""Local embedding model. Runs on this machine; the first use downloads it."""

from __future__ import annotations

from functools import cached_property
from typing import Protocol

MODEL = "BAAI/bge-small-en-v1.5"


class Embedder(Protocol):
    """What ingestion and search need from an embedding model."""

    name: str
    dim: int

    def count_tokens(self, text: str) -> int: ...
    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...
    def embed_query(self, text: str) -> list[float]: ...


class LocalEmbedder:
    """The model above, loaded on first use."""

    name = MODEL
    dim = 384

    @cached_property
    def _model(self):
        from fastembed import TextEmbedding

        return TextEmbedding(MODEL)

    @cached_property
    def _counter(self):
        from tokenizers import Tokenizer

        # A copy without truncation or padding: the model's own tokenizer caps at
        # 512, which would hide exactly the overflow the chunker must avoid.
        counter = Tokenizer.from_str(self._model.model.tokenizer.to_str())
        counter.no_truncation()
        counter.no_padding()
        return counter

    def count_tokens(self, text: str) -> int:
        return len(self._counter.encode(text, add_special_tokens=False).ids)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [v.tolist() for v in self._model.embed(texts, batch_size=32)]

    def embed_query(self, text: str) -> list[float]:
        return next(iter(self._model.query_embed(text))).tolist()
