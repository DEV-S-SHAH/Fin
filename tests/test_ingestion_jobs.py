"""Tests for the ingestion job model stub (ingestion/jobs.py)."""
from __future__ import annotations

import pytest

from ingestion.jobs import (STAGES, Budget, BudgetExceeded, JobState, JobStore,
                            unit_key)


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def store(tmp_path, clock) -> JobStore:
    return JobStore(tmp_path / "jobs", stale_after_seconds=60, clock=clock)


def test_enqueue_is_idempotent(store):
    a = store.enqueue("aapl", ["0001-25-000001"], "v1")
    b = store.enqueue("AAPL", ["0001-25-000001"], "v1")
    assert a.job_id == b.job_id
    assert len(a.units) == len(STAGES)


def test_new_extractor_version_is_a_new_job(store):
    a = store.enqueue("AAPL", ["acc"], "v1")
    b = store.enqueue("AAPL", ["acc"], "v2")
    assert a.job_id != b.job_id


def test_resume_skips_done_units_and_succeeds(store):
    job = store.enqueue("MSFT", ["acc"], "v1")
    store.start(job)
    keys = list(job.units)
    for k in keys[:2]:
        store.mark(job, k, "done")
    store.finish(job, budget_hit=True)
    assert job.state is JobState.PARTIAL
    assert set(job.remaining()) == set(keys[2:])

    resumed = store.get(job.job_id)
    store.start(resumed)
    for k in resumed.remaining():
        store.mark(resumed, k, "done")
    store.finish(resumed)
    assert store.get(job.job_id).state is JobState.SUCCEEDED


def test_budget_blocks_overspend():
    b = Budget(max_tokens=100)
    b.charge(60)
    with pytest.raises(BudgetExceeded):
        b.charge(41)
    assert b.spent_tokens == 60


def test_zero_budget_allows_no_llm_calls():
    with pytest.raises(BudgetExceeded):
        Budget().charge(1)


def test_stale_running_job_is_requeued(store, clock):
    job = store.enqueue("NVDA", ["acc"], "v1")
    store.start(job)
    clock.now += 30
    assert store.recover() == []          # heartbeat still fresh
    clock.now += 61
    revived = store.recover()
    assert [j.job_id for j in revived] == [job.job_id]
    assert store.get(job.job_id).state is JobState.QUEUED


def test_atomic_write_leaves_no_tmp_files(store):
    job = store.enqueue("TSLA", ["acc"], "v1")
    store.start(job)
    store.finish(job)
    assert not [p for p in store.root.iterdir() if ".tmp" in p.name]


def test_failed_job_can_be_requeued_but_succeeded_cannot(store):
    job = store.enqueue("AAPL", ["acc"], "v1")
    store.start(job)
    store.finish(job, error="boom")
    again = store.enqueue("AAPL", ["acc"], "v1")
    assert again.state is JobState.QUEUED  # failed -> fresh attempt

    store.start(again)
    for k in again.units:
        store.mark(again, k, "done")
    store.finish(again)
    assert store.enqueue("AAPL", ["acc"], "v1").state is JobState.SUCCEEDED


def test_unit_key_is_ticker_case_insensitive():
    assert unit_key("aapl", "a", "fetch", "v1") == unit_key("AAPL", "a", "fetch", "v1")
