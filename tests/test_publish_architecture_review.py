"""Tests for .github/scripts/publish_architecture_review.py."""

from __future__ import annotations

import importlib.util
import json
import pathlib
import subprocess
import sys

import pytest

SCRIPT_PATH = (
    pathlib.Path(__file__).resolve().parent.parent
    / ".github"
    / "scripts"
    / "publish_architecture_review.py"
)


def _load_module():
    spec = importlib.util.spec_from_file_location(
        "publish_architecture_review", SCRIPT_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["publish_architecture_review"] = module
    spec.loader.exec_module(module)
    return module


def _run_publisher(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    report_text: str,
    existing_issues: list[dict],
) -> tuple[int, list[list[str]], list[str]]:
    mod = _load_module()
    report_path = tmp_path / "report.md"
    report_path.write_text(report_text, encoding="utf-8")
    summary_path = tmp_path / "summary.md"

    calls: list[list[str]] = []
    written_bodies: list[str] = []

    def fake_run(
        cmd: list[str],
        capture_output: bool = False,
        text: bool = False,
        check: bool = False,
    ):
        calls.append(cmd)
        if cmd[:3] == ["gh", "label", "create"]:
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if cmd[:3] == ["gh", "issue", "list"]:
            return subprocess.CompletedProcess(
                cmd, 0, json.dumps(existing_issues), ""
            )
        if cmd[:3] == ["gh", "issue", "create"]:
            body_file = cmd[cmd.index("--body-file") + 1]
            written_bodies.append(pathlib.Path(body_file).read_text(encoding="utf-8"))
            return subprocess.CompletedProcess(
                cmd, 0, "https://github.com/org/repo/issues/42\n", ""
            )
        if cmd[:3] == ["gh", "issue", "edit"]:
            body_file = cmd[cmd.index("--body-file") + 1]
            written_bodies.append(pathlib.Path(body_file).read_text(encoding="utf-8"))
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if cmd[:3] == ["gh", "issue", "close"]:
            return subprocess.CompletedProcess(cmd, 0, "", "")
        raise AssertionError(f"Unexpected command: {cmd}")

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    monkeypatch.setenv("REPORT", str(report_path))
    monkeypatch.setenv("RUN_URL", "https://github.com/org/repo/actions/runs/99")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_path))

    rc = mod.main()
    return rc, calls, written_bodies


def test_opens_new_issue_when_none_exists(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    report = "# Review\n\nBody.\n\n<!-- architecture-review-fingerprint: alpha,beta -->\n"
    rc, calls, bodies = _run_publisher(tmp_path, monkeypatch, report, existing_issues=[])

    assert rc == 0
    assert any(c[:3] == ["gh", "issue", "create"] for c in calls)
    assert len(bodies) == 1
    assert "architecture-review-fingerprint: alpha,beta" in bodies[0]
    assert "actions/runs/99" in bodies[0]


def test_skips_update_when_fingerprint_matches(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    report = "# Review\n\nBody.\n\n<!-- architecture-review-fingerprint: alpha,beta -->\n"
    existing = [
        {
            "number": 7,
            "title": "Architecture review — daily scan",
            "body": "old\n<!-- architecture-review-fingerprint: alpha,beta -->",
        }
    ]
    rc, calls, bodies = _run_publisher(tmp_path, monkeypatch, report, existing)

    assert rc == 0
    assert bodies == []
    assert not any(c[:3] == ["gh", "issue", "edit"] for c in calls)
    assert not any(c[:3] == ["gh", "issue", "create"] for c in calls)


def test_updates_issue_and_closes_duplicates_when_fingerprint_changes(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    report = "# Review\n\nBody.\n\n<!-- architecture-review-fingerprint: alpha,gamma -->\n"
    existing = [
        {
            "number": 7,
            "title": "Architecture review — daily scan",
            "body": "old\n<!-- architecture-review-fingerprint: alpha,beta -->",
        },
        {
            "number": 8,
            "title": "Duplicate",
            "body": "dup",
        },
    ]
    rc, calls, bodies = _run_publisher(tmp_path, monkeypatch, report, existing)

    assert rc == 0
    assert any(c[:4] == ["gh", "issue", "edit", "7"] for c in calls)
    assert any(c[:4] == ["gh", "issue", "close", "8"] for c in calls)
    assert len(bodies) == 1
    assert "alpha,gamma" in bodies[0]


def test_truncation_preserves_fingerprint(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = _load_module()
    oversized = "x" * (mod.MAX_BODY + 500)
    report = f"{oversized}\n\n<!-- architecture-review-fingerprint: alpha,beta -->\n"

    rc, _calls, bodies = _run_publisher(tmp_path, monkeypatch, report, existing_issues=[])

    assert rc == 0
    assert len(bodies) == 1
    assert len(bodies[0]) <= 65_536
    match = mod.FINGERPRINT_RE.search(bodies[0])
    assert match is not None
    assert match.group(1) == "alpha,beta"
