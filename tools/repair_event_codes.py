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
"""

from __future__ import annotations

import argparse
import json
import re
import socket
import sys
from pathlib import Path
from typing import Any

#: A well-formed 8-K Item code: one digit, a point, two digits.
GOOD_ITEM = re.compile(r"^Item \d\.\d{2}$")
_SERVER_PORT = 9000


def _open(path: Path, read_only: bool) -> tuple[Any, Any]:
    import ladybug as lb

    db = lb.Database(str(path), read_only=read_only)
    return db, lb.Connection(db)


def find_malformed(path: Path | str) -> list[dict[str, str]]:
    """Events whose ``item_code`` is not ``Item N.NN``, with the filing each belongs to."""
    db, conn = _open(Path(path), read_only=True)
    try:
        rows = conn.execute(
            "MATCH (f:Filing)-[:DISCLOSES_EVENT]->(e:Event) RETURN e.id, f.id, e.item_code ORDER BY e.id"
        ).get_all()
    finally:
        conn.close()
        db.close()
    return [{"event": str(e), "filing": str(f), "item_code": str(c or "")}
            for e, f, c in rows if not GOOD_ITEM.match(str(c or ""))]


def repair(path: Path | str, apply: bool = False) -> dict[str, Any]:
    """Report the malformed events and, with ``apply``, delete them. Idempotent."""
    path = Path(path)
    found = find_malformed(path)
    deleted = 0
    if apply and found:
        db, conn = _open(path, read_only=False)
        try:
            for item in found:
                conn.execute("MATCH (e:Event {id: $id}) DETACH DELETE e", {"id": item["event"]})
                deleted += 1
        finally:
            conn.close()
            db.close()
    return {
        "malformed": len(found),
        "deleted": deleted,
        "filings": sorted({i["filing"] for i in found}),
        "events": found,
    }


def _server_listening() -> bool:
    try:
        with socket.create_connection(("127.0.0.1", _SERVER_PORT), timeout=0.5):
            return True
    except OSError:
        return False


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--db", default="data/sandbox.lbug", help="path to the .lbug database")
    ap.add_argument("--apply", action="store_true", help="delete the malformed events (default: report only)")
    args = ap.parse_args(argv)
    if args.apply and _server_listening():
        print(f"The web server on port {_SERVER_PORT} is running; stop it before --apply "
              "(LadybugDB allows a single writer).", file=sys.stderr)
        return 2
    try:
        report = repair(args.db, apply=args.apply)
    except Exception as exc:
        print(f"Could not open {args.db}: {exc}. If another process holds it, stop that first.", file=sys.stderr)
        return 1
    print(json.dumps({k: v for k, v in report.items() if k != "events"}, indent=2))
    if report["malformed"] and not args.apply:
        print("Report only. Re-run with --apply to delete, then re-ingest the filings listed above.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
