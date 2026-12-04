"""Remove 8-K events stored with a truncated Item code, so they can be re-ingested.

Before the parser fix, a heading written "Item 2.02." was stored as ``Item 2.0``
with the title ``2``. The fix gives those events a new id, and the loader only
inserts, so a re-ingest alone would leave the old event beside the new one.
This removes the malformed events (and nothing else) and lists the filings to
re-ingest. It does not guess the missing digit: the corrected event comes from
re-parsing the filing.

    python -m tools.repair_event_codes [--db PATH]            # report only
    python -m tools.repair_event_codes [--db PATH] --apply    # delete them

LadybugDB allows one writer. ``--apply`` refuses while the web server on port
9000 answers, and fails with a clear message if another process holds the file.

Only events with the exact corruption signature are deleted: a one-decimal code
("Item 2.0") whose title is a single digit (the digit the old parser gave back).
Any other malformed code is reported as ``unrecognised`` and left alone.

Order of use: back up ``data/sandbox.lbug``, run ``--apply``, then re-ingest the
listed filings straight away. Between the two steps those filings have no
event for that Item, and nothing here can restore it without the filing text.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

from sandbox_engine.parser import WELL_FORMED_ITEM_CODE
from tools.drain_staging import _server_is_reachable

#: What the old parser left behind: "Item 2.0" with the title "2".
_TRUNCATED_CODE = re.compile(r"^Item \d\.\d$")
_STRANDED_DIGIT = re.compile(r"^\d$")


def _open(path: Path, read_only: bool) -> tuple[Any, Any]:
    import ladybug as lb

    db = lb.Database(str(path), read_only=read_only)
    return db, lb.Connection(db)


def find_malformed(path: Path | str) -> list[dict[str, Any]]:
    """Events whose ``item_code`` is not ``Item N.NN``, with the filing each belongs to.

    ``truncated`` is True only for the known corruption signature (code with one
    decimal and a single-digit title); only those are ever deleted.
    """
    db, conn = _open(Path(path), read_only=True)
    try:
        rows = conn.execute(
            "MATCH (f:Filing)-[:DISCLOSES_EVENT]->(e:Event) "
            "RETURN e.id, f.id, e.item_code, e.item_title ORDER BY e.id"
        ).get_all()
    finally:
        conn.close()
        db.close()
    out = []
    for event, filing, code, title in rows:
        code = str(code or "")
        if WELL_FORMED_ITEM_CODE.match(code):
            continue
        out.append({
            "event": str(event), "filing": str(filing), "item_code": code,
            "truncated": bool(_TRUNCATED_CODE.match(code) and _STRANDED_DIGIT.match(str(title or "").strip())),
        })
    return out


def repair(path: Path | str, apply: bool = False) -> dict[str, Any]:
    """Report the malformed events and, with ``apply``, delete them. Idempotent."""
    path = Path(path)
    found = find_malformed(path)
    doomed = [i for i in found if i["truncated"]]
    deleted = 0
    if apply and doomed:
        db, conn = _open(path, read_only=False)
        try:
            for item in doomed:
                conn.execute("MATCH (e:Event {id: $id}) DETACH DELETE e", {"id": item["event"]})
                deleted += 1
        finally:
            conn.close()
            db.close()
    return {
        "malformed": len(doomed),
        "unrecognised": len(found) - len(doomed),
        "deleted": deleted,
        "filings": sorted({i["filing"] for i in doomed}),
        "events": found,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--db", default="data/sandbox.lbug", help="path to the .lbug database")
    ap.add_argument("--apply", action="store_true", help="delete the malformed events (default: report only)")
    args = ap.parse_args(argv)
    if args.apply and _server_is_reachable():
        print("The web server on port 9000 is running; stop it before --apply "
              "(LadybugDB allows a single writer).", file=sys.stderr)
        return 2
    try:
        report = repair(args.db, apply=args.apply)
    except Exception as exc:
        print(f"Could not open {args.db}: {exc}. If another process holds it, stop that first.", file=sys.stderr)
        return 1
    print(json.dumps({k: v for k, v in report.items() if k != "events"}, indent=2))
    if report["malformed"] and not args.apply:
        print("Report only. Back up the database, re-run with --apply, then re-ingest the filings listed above.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
