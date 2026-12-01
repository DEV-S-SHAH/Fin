#!/usr/bin/env python3
"""Publish the nightly architecture review to a single GitHub issue.

The report is written by an agent (stdout of `opencode run`). This script owns
the delivery: one rolling issue, replaced in place, and only when the
candidate fingerprint changed, so an unchanged codebase stays quiet.
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile

LABEL = "architecture-review"
LABEL_DESCRIPTION = "Automated nightly architecture review"
TITLE = "Architecture review — daily scan"
FINGERPRINT_RE = re.compile(r"architecture-review-fingerprint:\s*(.*?)\s*-->")
# GitHub rejects bodies over 65536 characters.
MAX_BODY = 60_000


def gh(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        ["gh", *args], capture_output=True, text=True, check=False
    )
    if check and result.returncode != 0:
        sys.exit(f"gh {' '.join(args)} failed:\n{result.stderr.strip()}")
    return result


def add_to_summary(markdown: str) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        print(markdown)
        return
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(markdown + "\n")


def main() -> int:
    report_path = pathlib.Path(os.environ["REPORT"])
    text = report_path.read_text(encoding="utf-8").strip()
    if not text:
        sys.exit("The report is empty; nothing to publish.")

    match = FINGERPRINT_RE.search(text)
    if match is None:
        sys.exit("The report has no architecture-review-fingerprint line.")
    fingerprint = match.group(1)

    run_url = os.environ.get("RUN_URL", "")
    footer = (
        "\n\n---\n\n"
        "<sub>Written by the nightly `improve-codebase-architecture` run"
        + (f" ([run log]({run_url}))" if run_url else "")
        + ". This body is replaced only when the candidates change.</sub>"
    )
    if len(text) + len(footer) > MAX_BODY:
        trailer = (
            f"\n\n*(report truncated)*\n\n"
            f"<!-- architecture-review-fingerprint: {fingerprint} -->"
        )
        budget = max(0, MAX_BODY - len(footer) - len(trailer))
        text = text[:budget] + trailer
    body = text + footer

    # The label does not exist on a fresh repository.
    gh(
        "label",
        "create",
        LABEL,
        "--description",
        LABEL_DESCRIPTION,
        "--color",
        "1D76DB",
        check=False,
    )

    listing = gh(
        "issue",
        "list",
        "--label",
        LABEL,
        "--state",
        "open",
        "--limit",
        "10",
        "--json",
        "number,body,title",
    )
    issues = json.loads(listing.stdout or "[]")

    if issues:
        issue = issues[0]
        previous = FINGERPRINT_RE.search(issue.get("body") or "")
        if previous is not None and previous.group(1) == fingerprint:
            add_to_summary(
                f"Architecture review: candidates unchanged (`{fingerprint}`); "
                f"issue #{issue['number']} left untouched."
            )
            print("Candidates unchanged; not updating the issue.")
            return 0

    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", suffix=".md", delete=False
    ) as handle:
        handle.write(body)
        body_path = handle.name

    try:
        if issues:
            number = issues[0]["number"]
            gh("issue", "edit", str(number), "--body-file", body_path)
            # GitHub does not notify on issue body edits; post a short comment so
            # subscribers are notified when candidates actually change.
            comment_body = (
                f"Updated architecture review findings (fingerprint `{fingerprint}`)."
                + (f" [Run log]({run_url})" if run_url else "")
            )
            gh("issue", "comment", str(number), "--body", comment_body)
            action = "updated"
            # A second open issue means an earlier run created a duplicate.
            for duplicate in issues[1:]:
                gh(
                    "issue",
                    "close",
                    str(duplicate["number"]),
                    "--comment",
                    "Superseded by the rolling architecture review issue.",
                    check=False,
                )
        else:
            created = gh(
                "issue",
                "create",
                "--title",
                TITLE,
                "--label",
                LABEL,
                "--body-file",
                body_path,
            )
            number = int(created.stdout.strip().rstrip("/").rsplit("/", 1)[-1])
            action = "opened"
    finally:
        os.unlink(body_path)

    add_to_summary(
        f"Architecture review {action} issue #{number} (fingerprint `{fingerprint}`)."
    )
    print(f"{action} issue #{number}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
