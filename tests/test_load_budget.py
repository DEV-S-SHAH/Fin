"""The staged load stays inside its RAM budget and has one writer (ADR-0007)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import ladybug as lb
import pyarrow as pa

from sandbox_engine import loader as loader_mod
from sandbox_engine.buffer import StageBuffer
from sandbox_engine.config import EMBEDDING_DIM, MEMORY_BUDGET_BYTES
from sandbox_engine.loader import BulkLoader, WriterBusyError, batch_rows_for

MB = 1024 * 1024


def chunk_rows(n: int, text_bytes: int = 2000) -> list[dict]:
    body = "x" * text_bytes
    return [
        {"id": f"c{i}", "ticker": "AAPL", "form_type": "10-K", "item_code": "7",
         "section": "Item 7", "section_path": "10-K > Item 7", "chunk_index": i,
         "text": f"{i} {body}", "embedding": [0.01 * (i % 7 + 1)] * EMBEDDING_DIM,
         "cik": "0000320193"}
        for i in range(n)
    ]


class BudgetTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def test_the_default_budget_is_500_mb(self) -> None:
        self.assertEqual(MEMORY_BUDGET_BYTES, 500 * MB)

    def test_batch_size_shrinks_as_rows_get_wider(self) -> None:
        narrow = batch_rows_for("Company", 100 * MB)
        wide = batch_rows_for("NarrativeChunk", 100 * MB)
        self.assertGreater(narrow, wide)
        self.assertGreaterEqual(wide, 100)

    def test_a_load_larger_than_the_budget_is_done_in_bounded_batches(self) -> None:
        # ~45 MB of chunk text and vectors against the real 500 MB budget. The
        # engine sizes a vector column's node-group chunk up front (about
        # 128 MB at 256 dimensions), so a pool under ~200 MB cannot load any
        # chunk at all and the budget cannot be shrunk for a test.
        buffer = StageBuffer(self.tmp / "stage", batch_rows=4000)
        buffer.add("NarrativeChunk", chunk_rows(12000))
        buffer.spill()
        budget = MEMORY_BUDGET_BYTES
        peak = 0
        loader_pool = 0
        real = BulkLoader._insert_nodes

        def watch(self, table, arrow):
            nonlocal peak
            peak = max(peak, arrow.nbytes)
            return real(self, table, arrow)

        with mock.patch.object(BulkLoader, "_insert_nodes", watch):
            with BulkLoader(self.tmp / "g.lbug", memory_budget_bytes=budget) as loader:
                report = loader.load(buffer)
                stored = loader.counts()["NarrativeChunk"]
                loader_pool = loader.buffer_pool_bytes
        self.assertEqual(stored, 12000)
        self.assertEqual(report.inserted["NarrativeChunk"], 12000)
        self.assertLess(peak, (budget - loader_pool) // 2)
        self.assertGreater(report.batches["NarrativeChunk"], 1)

    def test_the_engine_buffer_pool_is_capped_at_60_percent_of_the_budget(self) -> None:
        with BulkLoader(self.tmp / "g.lbug", memory_budget_bytes=100 * MB) as loader:
            self.assertLessEqual(loader.buffer_pool_bytes, 60 * MB)


class SingleWriterTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "g.lbug"

    def test_a_second_writer_is_refused_while_the_first_is_open(self) -> None:
        with BulkLoader(self.path):
            with self.assertRaises(WriterBusyError) as ctx:
                BulkLoader(self.path)
        self.assertIn("single writer", str(ctx.exception).lower())

    def test_the_lock_is_released_on_close(self) -> None:
        with BulkLoader(self.path):
            pass
        with BulkLoader(self.path):
            pass

    def test_the_lock_is_released_when_opening_fails(self) -> None:
        with mock.patch.object(loader_mod.lb, "Database", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                BulkLoader(self.path)
        with BulkLoader(self.path):
            pass


if __name__ == "__main__":
    unittest.main()
