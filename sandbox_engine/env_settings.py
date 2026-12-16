"""Read a setting from the environment or a local ``.env`` file.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

from .config import parse_number

log = logging.getLogger("graphrag_ui")


HERE = Path(__file__).resolve().parent

# ---------------------------------------------------------------------------
# RAG configuration
# ---------------------------------------------------------------------------

def _env_files() -> list[Path]:
    """Env files to read, nearest first: this package, then the repo root."""
    return [HERE / ".env", HERE.parent / ".env"]


#: What each env file last parsed to, used while it cannot be read.
_last_good: dict[Path, dict[str, str]] = {}


def _parse(env_file: Path) -> dict[str, str]:
    """``KEY=value`` pairs of one file. These are read on live requests, so a
    half-saved or non-UTF-8 file keeps the last good values instead of raising."""
    try:
        if not env_file.is_file():
            return {}
        text = env_file.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        log.warning("cannot read %s (%s); keeping its last values", env_file, type(exc).__name__)
        return _last_good.get(env_file, {})
    found: dict[str, str] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        name, _, value = stripped.partition("=")
        # A NUL cannot go into os.environ; start-up copies these there.
        if "\0" not in stripped:
            found[name.strip()] = value.strip().strip("'\"")
    _last_good[env_file] = found
    return found


def env_map() -> dict[str, str]:
    """Parsed ``KEY=value`` pairs from every env file, nearest file winning."""
    found: dict[str, str] = {}
    for env_file in reversed(_env_files()):
        found.update(_parse(env_file))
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


def number(name: str, default: Any) -> Any:
    """A numeric :func:`setting`, typed like *default*."""
    return parse_number(name, setting(name), default)
