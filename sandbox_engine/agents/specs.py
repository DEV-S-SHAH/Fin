"""Specialists and skills are Markdown files with a few frontmatter lines."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

_ROOT = Path(__file__).resolve().parent / "specs"


class Spec(NamedTuple):
    name: str
    label: str
    description: str
    tools: tuple[str, ...]
    steps: int
    body: str


def _read(path: Path) -> Spec:
    _, head, body = path.read_text(encoding="utf-8").split("---", 2)
    meta = dict(line.split(":", 1) for line in head.strip().splitlines())
    meta = {k.strip(): v.strip() for k, v in meta.items()}
    return Spec(
        name=meta["name"], label=meta.get("label", meta["name"]),
        description=meta["description"],
        tools=tuple(t.strip() for t in meta.get("tools", "").strip("[]").split(",") if t.strip()),
        steps=int(meta.get("steps", 0)), body=body.strip())


@lru_cache(maxsize=None)
def load(kind: str) -> dict[str, Spec]:
    """``load("agents")`` or ``load("skills")``, by name."""
    return {s.name: s for s in map(_read, sorted((_ROOT / kind).glob("*.md")))}
