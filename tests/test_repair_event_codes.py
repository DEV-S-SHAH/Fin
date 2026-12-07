"""Clean-up of 8-K events stored with a truncated Item code (ticket 17).

Fixing the parser changes the id of every event it used to mangle, and the
loader only inserts: a re-ingest alone would leave the old ``Item 2.0`` event
beside the new ``Item 2.02`` one, so a count by Item would double. The repair
removes only the malformed events, and says which filings to re-ingest.
"""
import tempfile
import unittest
from pathlib import Path

from sandbox_engine import graph_store
from sandbox_engine.ddl import ensure_schema
from tools.repair_event_codes import find_malformed, repair

lb = graph_store.lb


def build(path: Path) -> None:
    db = lb.Database(str(path))
    c = lb.Connection(db)
    ensure_schema(c)
    c.execute("CREATE (:Company {ticker:'MSFT', name:'Microsoft', cik:'1'})")
    for fid, filed in (("f1", "2026-01-28"), ("f2", "2026-04-29")):
        c.execute("CREATE (:Filing {id:$i, form_type:'8-K', filing_date: date($d), accession_number:$i})",
                  {"i": fid, "d": filed})
        c.execute("MATCH (a:Company {ticker:'MSFT'}), (f:Filing {id:$i}) CREATE (a)-[:SUBMITTED]->(f)", {"i": fid})
    # f1: a truncated code with the digit stranded in the title, and a good event.
    # f2: only well-formed events.
    # e4 is malformed but does not carry the corruption signature (its title is real text).
    for eid, fid, code, title in (("e1", "f1", "Item 2.0", "2"), ("e2", "f1", "Item 9.01", "Financial Statements and Exhibits"),
                                  ("e3", "f2", "Item 2.02", "Results of Operations and Financial Condition"),
                                  ("e4", "f2", "Item 2.5", "Something Else")):
        c.execute("CREATE (:Event {id:$e, item_code:$c, item_title:$t, summary:'s'})", {"e": eid, "c": code, "t": title})
        c.execute("MATCH (f:Filing {id:$f}), (e:Event {id:$e}) CREATE (f)-[:DISCLOSES_EVENT]->(e)", {"f": fid, "e": eid})
    del c, db


class RepairTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "t.lbug"
        build(self.path)

    def events(self):
        db = lb.Database(str(self.path), read_only=True)
        conn = lb.Connection(db)
        try:
            return [r[0] for r in conn.execute("MATCH (e:Event) RETURN e.id ORDER BY e.id").get_all()]
        finally:
            conn.close()
            db.close()

    def test_a_dry_run_reports_and_changes_nothing(self):
        report = repair(self.path, apply=False)
        self.assertEqual((report["malformed"], report["unrecognised"]), (1, 1))
        self.assertEqual(report["deleted"], 0)
        self.assertEqual(report["filings"], ["f1"])
        self.assertEqual(self.events(), ["e1", "e2", "e3", "e4"])

    def test_apply_removes_only_the_malformed_event(self):
        report = repair(self.path, apply=True)
        self.assertEqual((report["malformed"], report["deleted"]), (1, 1))
        self.assertEqual(self.events(), ["e2", "e3", "e4"])

    def test_it_is_idempotent(self):
        repair(self.path, apply=True)
        again = repair(self.path, apply=True)
        self.assertEqual((again["malformed"], again["deleted"]), (0, 0))
        self.assertEqual(self.events(), ["e2", "e3", "e4"])

    def test_find_malformed_names_the_filing_and_the_code(self):
        found = find_malformed(self.path)
        self.assertEqual(found, [
            {"event": "e1", "filing": "f1", "item_code": "Item 2.0", "truncated": True},
            {"event": "e4", "filing": "f2", "item_code": "Item 2.5", "truncated": False},
        ])

    def test_a_malformed_code_without_the_signature_is_reported_but_never_deleted(self):
        report = repair(self.path, apply=True)
        self.assertEqual(report["unrecognised"], 1)
        self.assertIn("e4", self.events())

    def test_apply_refuses_while_the_server_is_running_and_touches_nothing(self):
        import tools.repair_event_codes as tool
        original = tool._server_is_reachable
        tool._server_is_reachable = lambda *a, **k: True
        try:
            self.assertEqual(tool.main(["--db", str(self.path), "--apply"]), 2)
        finally:
            tool._server_is_reachable = original
        self.assertEqual(self.events(), ["e1", "e2", "e3", "e4"])

    def test_a_report_never_needs_the_server_check(self):
        import tools.repair_event_codes as tool
        original = tool._server_is_reachable
        tool._server_is_reachable = lambda *a, **k: True
        try:
            self.assertEqual(tool.main(["--db", str(self.path)]), 0)
        finally:
            tool._server_is_reachable = original


if __name__ == "__main__":
    unittest.main()
