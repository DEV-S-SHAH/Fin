"""One bad setting, file or graph must not stop the whole server."""
from __future__ import annotations

import subprocess
import sys

import pytest

from sandbox_engine import env_settings, graph_store
from sandbox_engine.background import BackgroundIngestQueue
from sandbox_engine.query_ui import _is_graph_failure, readiness_payload
from sandbox_engine.router import graph_has_company, RouterDatabaseError


@pytest.mark.parametrize("raw", ["fifteen", "-1", "nan", "inf", ""])
def test_an_unusable_number_falls_back_to_the_default(monkeypatch, raw):
    monkeypatch.setenv("GRAPH_QUERY_TIMEOUT", raw)
    monkeypatch.setattr(env_settings, "env_map", dict)

    assert env_settings.number("GRAPH_QUERY_TIMEOUT", 15.0) == 15.0


def test_the_engine_imports_with_a_typo_in_a_number_setting():
    code = "import sandbox_engine.query_ui as q; print(q.MAX_CONNECTIONS)"
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                          env={"PATH": "/usr/bin:/bin", "MAX_CONNECTIONS": "lots",
                               "RAG_TIMEOUT": "9OO"})

    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "256"


def test_the_package_does_not_load_the_build_pipeline():
    code = "import sys, sandbox_engine; print('sandbox_engine.parser' in sys.modules)"
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)

    assert done.stdout.strip() == "False"
    import sandbox_engine

    assert sandbox_engine.FilingParser.__name__ == "FilingParser"


def test_a_bad_save_of_env_keeps_the_last_values(monkeypatch, tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("RAG_ANSWER_MODE=hybrid\n", encoding="utf-8")
    monkeypatch.setattr(env_settings, "_env_files", lambda: [env_file])
    assert env_settings.env_map() == {"RAG_ANSWER_MODE": "hybrid"}

    env_file.write_bytes(b"\xff\xfe broken")

    assert env_settings.env_map() == {"RAG_ANSWER_MODE": "hybrid"}


@pytest.mark.parametrize("content", [b"\xff\xfe", b"[1, 2]\n", b"{not json\n"])
def test_a_bad_staging_file_is_skipped(tmp_path, content):
    (tmp_path / "BAD.jsonl").write_bytes(content)
    (tmp_path / "RIVN.jsonl").write_text('{"status": "staged"}\n', encoding="utf-8")

    queue = BackgroundIngestQueue(staging_dir=tmp_path)

    assert queue.in_flight_tickers == {"RIVN"}
    assert queue.is_staged("BAD") is False
    queue.shutdown()


def test_a_damaged_database_gives_a_graph_that_says_so(tmp_path):
    damaged = tmp_path / "sandbox.db"
    damaged.write_bytes(b"not a database" * 100)

    kg = graph_store.open_graph(damaged)

    assert isinstance(kg, graph_store.UnavailableGraph)
    with pytest.raises(graph_store.GraphError, match="did not open"):
        kg.has_company("AAPL")
    payload = readiness_payload(kg, "t")
    assert not payload["ready"]
    kg.close()


def test_a_routing_failure_is_recognised_as_a_graph_failure(tmp_path):
    kg = graph_store.UnavailableGraph(tmp_path, RuntimeError("damaged"))

    with pytest.raises(RouterDatabaseError) as caught:
        graph_has_company(kg, "AAPL")

    assert _is_graph_failure(caught.value)
    assert not _is_graph_failure(ValueError("other"))


def test_no_database_at_all_is_still_reported_as_none(monkeypatch):
    monkeypatch.setattr(graph_store, "resolve_db_path", lambda: None)

    assert graph_store.open_graph() is None
