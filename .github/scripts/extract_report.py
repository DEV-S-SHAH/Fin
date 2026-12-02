#!/usr/bin/env python3
"""Pull the architecture review out of ``opencode run --format json`` output.

``opencode run`` writes one JSON object per line. Assistant text arrives as
``{"type": "text", "part": {"text": ...}}``. A model sometimes emits the report
and then a short summary; the plain-text mode would keep only the summary, so
the workflow reads JSON and this script picks the last message that carries the
fingerprint line, trimming anything the model wrote after it.

Usage::

    opencode run --format json ... > run.jsonl
    python3 .github/scripts/extract_report.py run.jsonl > report.md
"""

from __future__ import annotations

import datetime
import json
import sys

FINGERPRINT = "architecture-review-fingerprint:"
CANDIDATES_HEADING = "## candidates"


def text_messages(lines: list[str]) -> list[str]:
    """Join each message's text parts, preserving message order."""
    order: list[str] = []
    chunks: dict[str, list[str]] = {}
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("type") != "text":
            continue
        part = event.get("part") or {}
        text = part.get("text")
        if not text:
            continue
        message_id = part.get("messageID") or ""
        if message_id not in chunks:
            chunks[message_id] = []
            order.append(message_id)
        chunks[message_id].append(text)
    return ["".join(chunks[message_id]) for message_id in order]


def trim_to_fingerprint(text: str) -> str:
    """Keep the report up to its fingerprint line, dropping any trailing prose."""
    lines = text.splitlines()
    for index in range(len(lines) - 1, -1, -1):
        if FINGERPRINT in lines[index]:
            return "\n".join(lines[: index + 1])
    return text


def normalize_report(text: str) -> str:
    """Drop a spoken preamble and guarantee the report opens with its heading."""
    lines = text.splitlines()
    start = next(
        (
            index
            for index, line in enumerate(lines)
            if line.strip().lower() == CANDIDATES_HEADING
        ),
        None,
    )
    if start is not None:
        lines = lines[start:]
    body = "\n".join(lines).strip()
    if not body.startswith("# "):
        body = f"# Architecture review — {datetime.date.today().isoformat()}\n\n{body}"
    return body


def main() -> int:
    if len(sys.argv) != 2:
        sys.exit("usage: extract_report.py <opencode-jsonl>")
    try:
        with open(sys.argv[1], encoding="utf-8", errors="replace") as handle:
            lines = handle.readlines()
    except OSError as exc:
        sys.exit(f"cannot read {sys.argv[1]}: {exc}")

    candidates = [
        normalize_report(trim_to_fingerprint(message))
        for message in text_messages(lines)
        if FINGERPRINT in message
    ]
    if not candidates:
        sys.exit("no assistant message carried the fingerprint line")
    sys.stdout.write(candidates[-1].strip() + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
