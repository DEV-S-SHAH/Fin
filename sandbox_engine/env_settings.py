"""Read a setting from the environment or a local ``.env`` file.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from .retrieval import (  # noqa: F401  (re-exported: callers and tests import these from here)
    Retrieval, Retriever, _bound_metric_periods, _is_overview_question, _names_issuer,
    _owned_risk_ids, _period_label, _prune_filings, _segment_name_matches,
    _wants_section_index, merge_edges, merge_nodes, retriever_for,
)

log = logging.getLogger("graphrag_ui")


HERE = Path(__file__).resolve().parent

# ---------------------------------------------------------------------------
# RAG configuration
# ---------------------------------------------------------------------------

def _env_files() -> list[Path]:
    """Env files to read, nearest first: this package, then the repo root."""
    return [HERE / ".env", HERE.parent / ".env"]


def env_map() -> dict[str, str]:
    """Parsed ``KEY=value`` pairs from every env file, nearest file winning."""
    found: dict[str, str] = {}
    for env_file in reversed(_env_files()):
        if not env_file.is_file():
            continue
        for line in env_file.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            name, _, value = stripped.partition("=")
            found[name.strip()] = value.strip().strip("'\"")
    return found


def setting(name: str, default: str = "") -> str:
    """One RAG setting: the environment first, then the env files.

    Reading the files is what makes the documented setup work. The variables
    below are process environment today, so a ``.env`` that sets ``RAG_BACKEND``
    would be ignored and the server would quietly come up on Ollama instead --
    the configuration looks applied and is not.
    """
    value = os.environ.get(name, "").strip()
    return value or env_map().get(name, "").strip() or default
