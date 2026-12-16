"""Standalone sandbox ingestion and query engine for SEC filings.

A self-contained verification harness for one pipeline, isolated from the
repository's root-level scripts so a change here cannot break them and a bug in
them cannot hide a bug here::

    HTML  --parser-->  dicts  --buffer-->  Arrow/Parquet  --hydra_graph-->  HydraDB
          --memory_graph-->  5 Cypher verdicts

Stages, one module each:

============  ==========================================  ==================
Module        Responsibility                              Imports
============  ==========================================  ==================
``config``    Paths, the 3-filing scope, tunables         stdlib only
``parser``    Zero-LLM HTML extraction                    pandas, bs4
``entity_resolver``  Canonical identity, deduplication    stdlib only
``buffer``    Arrow RecordBatches, Parquet spill          pyarrow
``hydra_graph``  Writes and reads back the graph in HydraDB  neo4j
``memory_graph`` The queryable copy, and graph files        sqlite3
``benchmarks`` 5 Cypher verification benchmarks           (buffer contract)
============  ==========================================  ==================

Entity identity
---------------

No two nodes mean the same thing. :mod:`sandbox_engine.entity_resolver` owns
what a node's identity *is*: :func:`~sandbox_engine.entity_resolver.
canonical_concept` folds the surface variations a filing uses for one concept
(``"iPhone"`` and ``"iPhone®"``, ``"China (1)"`` and ``"China"``) into one
name, and :class:`~sandbox_engine.entity_resolver.ConceptRegistry` mints one
node id per ``(kind, period)`` and links every filing in a run to it. A segment
named in both the 10-K and the 10-Q is therefore one ``Segment`` node, not two.

The registry is shared for the whole run and persisted next to the report, so a
re-ingest resolves onto the nodes the previous run created instead of building a
second copy.

The table contract -- column order, primary keys, rel endpoints -- is declared
once in :mod:`sandbox_engine.buffer` and imported by ``hydra_graph`` and
``memory_graph``, so what is stored and what is queried cannot drift apart.

Scope is the document tree, not a list
--------------------------------------

:func:`sandbox_engine.config.resolve_scope` walks
``sandbox_engine/data/<company>/<year>/<form>/`` and returns every filing it
finds, so the pipeline is universal: a new issuer is a new folder, no config
edit. The verification harness re-runs in seconds after every change, and an
empty tree fails loudly rather than reporting an empty artifact as success.

Dependencies: ``neo4j``, ``pyarrow``, ``pandas``, ``beautifulsoup4``, ``lxml``.
"""

from __future__ import annotations

import importlib
from typing import Any

# Loaded on first use. Importing the package must not pull in the build pipeline:
# a fault in the parser or loader would then stop the server from starting.
_EXPORTS = {
    "benchmarks": ("BenchmarkResult", "period_of", "run_all"),
    "buffer": ("NODE_TABLES", "PRIMARY_KEYS", "REL_TABLES", "StageBuffer", "arrow_schema", "to_arrow"),
    "config": ("ABSENT_YEAR", "COPY_THRESHOLD", "VERSION", "Paths", "default_paths", "resolve_scope"),
    "entity_resolver": ("CanonicalEntity", "Concept", "ConceptRegistry", "EntityRegistry",
                        "Resolution", "canonical_concept", "resolve_subgraph"),
    "parser": ("ExtractionResult", "FilingParser"),
}
_HOME = {name: module for module, names in _EXPORTS.items() for name in names}


def __getattr__(name: str) -> Any:
    module = _HOME.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(importlib.import_module(f".{module}", __name__), name)
    globals()[name] = value
    return value


__all__ = [
    "ABSENT_YEAR",
    "BenchmarkResult",
    "COPY_THRESHOLD",
    "CanonicalEntity",
    "Concept",
    "ConceptRegistry",
    "EntityRegistry",
    "ExtractionResult",
    "FilingParser",
    "NODE_TABLES",
    "Paths",
    "PRIMARY_KEYS",
    "REL_TABLES",
    "Resolution",
    "StageBuffer",
    "VERSION",
    "arrow_schema",
    "canonical_concept",
    "default_paths",
    "period_of",
    "resolve_scope",
    "resolve_subgraph",
    "run_all",
    "to_arrow",
]
