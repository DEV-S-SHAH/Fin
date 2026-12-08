"""Settings from the environment, falling back to the project's ``.env`` file."""

from __future__ import annotations

import os
from pathlib import Path

_ENV_FILE = Path(__file__).resolve().parent.parent / ".env"


def get(name: str) -> str:
    if os.environ.get(name):
        return os.environ[name]
    if _ENV_FILE.is_file():
        for line in _ENV_FILE.read_text().splitlines():
            key, found, value = line.partition("=")
            if found and key.strip() == name:
                return value.strip().strip("\"'")
    return ""
