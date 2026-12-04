"""Ingestion job model (stub): resumable, budgeted, idempotent on-demand jobs.

Design lives in ``.scratch/professional-ingestion/issues/07-ingestion-job-model.md``.
This module is deliberately *not wired into* ``BackgroundIngestQueue`` or the
batch CLI yet; it defines the lifecycle those callers will adopt.

Invariants
----------
* **Idempotent.** A unit of work is keyed by ``(ticker, accession, stage,
  extractor_version)``. Re-enqueueing the same job returns the existing one and
  a resumed job skips units already ``done``.
* **Atomic.** State is written ``.tmp`` then ``os.replace``; a reader never sees
  a half-written file.
* **Never opens LadybugDB.** Jobs stop at ``staged``. Loading into the graph is a
  separate single-writer step (``tools/drain_staging.py``), so a job can never
  contend for the write lock or run while the server holds the database.
* **Off the request path.** The Tier-1 2.5 s SLA path may only call
  :meth:`JobStore.enqueue` (an O(1) file write); it never runs a job.
* **Budgeted.** An LLM spend/token cap stops the job as ``partial`` with the
  remaining units listed, never silently truncating.
* **Crash-safe.** A ``running`` job whose heartbeat is older than
  ``stale_after_seconds`` is returned to ``queued`` by :meth:`JobStore.recover`.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Iterable, Optional

#: Stages of one document, in order. ``staged`` is the last stage a job runs.
STAGES: tuple[str, ...] = ("fetch", "parse", "extract", "staged")


class JobState(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    PARTIAL = "partial"      # budget exhausted or interrupted; resumable
    SUCCEEDED = "succeeded"  # every unit done, awaiting the single-writer load
    FAILED = "failed"        # a unit failed permanently (see ``error``)
    CANCELLED = "cancelled"


_TERMINAL = frozenset({JobState.SUCCEEDED, JobState.FAILED, JobState.CANCELLED})


class BudgetExceeded(RuntimeError):
    """The job's LLM budget is spent; the job stops as ``partial``."""


@dataclass
class Budget:
    max_tokens: int = 0          # 0 = no LLM calls allowed in this job
    spent_tokens: int = 0

    def charge(self, tokens: int) -> None:
        if self.spent_tokens + tokens > self.max_tokens:
            raise BudgetExceeded(
                f"token budget {self.max_tokens} would be exceeded "
                f"({self.spent_tokens}+{tokens})"
            )
        self.spent_tokens += tokens


def unit_key(ticker: str, accession: str, stage: str, extractor_version: str) -> str:
    raw = "\x1f".join((ticker.strip().upper(), accession, stage, extractor_version))
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


@dataclass
class Job:
    job_id: str
    ticker: str
    state: JobState = JobState.QUEUED
    #: ``unit_key`` -> "pending" | "done" | "failed" | "quarantined"
    units: dict[str, str] = field(default_factory=dict)
    budget: Budget = field(default_factory=Budget)
    heartbeat: float = 0.0
    error: str = ""
    attempts: int = 0

    def remaining(self) -> list[str]:
        return [k for k, v in self.units.items() if v != "done"]

    def to_json(self) -> str:
        d = asdict(self)
        d["state"] = self.state.value
        return json.dumps(d, sort_keys=True)

    @classmethod
    def from_json(cls, text: str) -> "Job":
        d = json.loads(text)
        d["state"] = JobState(d["state"])
        d["budget"] = Budget(**d["budget"])
        return cls(**d)


class JobStore:
    """File-backed job state plus an append-only progress event log."""

    def __init__(self, root: Path | str, stale_after_seconds: float = 120.0,
                 clock=time.time) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.stale_after_seconds = stale_after_seconds
        self._clock = clock
        self._lock = threading.Lock()

    # -- paths ---------------------------------------------------------
    def _path(self, job_id: str) -> Path:
        return self.root / f"{job_id}.json"

    def _events(self, job_id: str) -> Path:
        return self.root / f"{job_id}.events.jsonl"

    # -- persistence ---------------------------------------------------
    def _write(self, job: Job) -> None:
        path = self._path(job.job_id)
        tmp = path.with_suffix(f".tmp.{os.getpid()}.{threading.get_ident()}")
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(job.to_json())
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)

    def get(self, job_id: str) -> Optional[Job]:
        try:
            return Job.from_json(self._path(job_id).read_text(encoding="utf-8"))
        except (OSError, ValueError, KeyError):
            return None

    def emit(self, job: Job, stage: str, message: str) -> None:
        """Progress event the UI can stream. Append-only, never rewritten."""
        line = json.dumps({"t": self._clock(), "stage": stage, "msg": message,
                           "state": job.state.value})
        with open(self._events(job.job_id), "a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    # -- lifecycle -----------------------------------------------------
    def enqueue(self, ticker: str, accessions: Iterable[str],
                extractor_version: str, max_tokens: int = 0) -> Job:
        """O(1)-ish and idempotent: the same (ticker, accessions, version) is one job."""
        ticker = ticker.strip().upper()
        units = {unit_key(ticker, acc, st, extractor_version): "pending"
                 for acc in accessions for st in STAGES}
        job_id = hashlib.sha1(("\x1f".join(sorted(units))).encode()).hexdigest()[:16]
        with self._lock:
            existing = self.get(job_id)
            if existing is not None and existing.state not in (JobState.FAILED,
                                                               JobState.CANCELLED):
                return existing
            job = Job(job_id=job_id, ticker=ticker, units=units,
                      budget=Budget(max_tokens=max_tokens),
                      heartbeat=self._clock())
            self._write(job)
            self.emit(job, "queue", f"queued {len(units)} units for {ticker}")
            return job

    def start(self, job: Job) -> Job:
        with self._lock:
            job.state = JobState.RUNNING
            job.attempts += 1
            job.heartbeat = self._clock()
            self._write(job)
        return job

    def beat(self, job: Job) -> None:
        job.heartbeat = self._clock()
        with self._lock:
            self._write(job)

    def mark(self, job: Job, key: str, status: str) -> None:
        job.units[key] = status
        self.beat(job)

    def finish(self, job: Job, *, error: str = "", budget_hit: bool = False) -> Job:
        if error:
            job.state, job.error = JobState.FAILED, error
        elif budget_hit or job.remaining():
            job.state = JobState.PARTIAL
        else:
            job.state = JobState.SUCCEEDED
        with self._lock:
            self._write(job)
        self.emit(job, "finish", job.state.value)
        return job

    def recover(self) -> list[Job]:
        """Return crashed ``running`` jobs (stale heartbeat) to ``queued``."""
        revived: list[Job] = []
        now = self._clock()
        for path in self.root.glob("*.json"):
            job = self.get(path.stem)
            if (job and job.state is JobState.RUNNING
                    and now - job.heartbeat > self.stale_after_seconds):
                job.state = JobState.QUEUED
                with self._lock:
                    self._write(job)
                self.emit(job, "recover", "stale heartbeat; requeued")
                revived.append(job)
        return revived
