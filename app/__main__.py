"""``python -m app ingest`` and ``python -m app search TICKER "question"``."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .ingest.pipeline import ingest_filing, read_filing
from .models.embed import LocalEmbedder
from .retrieve.hybrid import search
from .store import db

FILINGS = Path("sandbox_engine/data")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("ingest", help="load saved filings into PostgreSQL").add_argument(
        "folder", nargs="?", type=Path, default=FILINGS)
    find = commands.add_parser("search", help="hybrid search over one company's filings")
    find.add_argument("ticker")
    find.add_argument("question")
    args = parser.parse_args(argv)

    try:
        conn = db.connect()
    except db.Unavailable as exc:
        print(exc, file=sys.stderr)
        return 1
    with conn:
        db.ensure_schema(conn)
        embedder = LocalEmbedder()
        if args.command == "ingest":
            paths = sorted(args.folder.rglob("*.htm"))
            if not paths:
                print(f"no .htm filings under {args.folder}", file=sys.stderr)
                return 1
            for path in paths:
                print(f"{ingest_filing(conn, read_filing(path), embedder):5d} new chunks  {path.name}", flush=True)
            return 0
        company = conn.execute("SELECT cik FROM company WHERE ticker = %s", (args.ticker.upper(),)).fetchone()
        if not company:
            print(f"{args.ticker.upper()} has not been ingested", file=sys.stderr)
            return 1
        for hit in search(conn, company[0], args.question, embedder=embedder):
            print(f"\n[{hit.ticker} {hit.form} filed {hit.filed}, {hit.section}] matched by {' + '.join(hit.matched_by)}")
            print(" ".join(hit.text.split())[:300])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
