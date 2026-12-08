"""The command line.

    python -m app setup                      create the database and download the model
    python -m app ask TSLA "board meetings"  fetch what is needed from SEC, then answer with sources
    python -m app find TSLA "impact report"  find openly published PDFs and store them
    python -m app add TSLA minutes.pdf       add your own documents, or a link to a PDF
    python -m app ingest [folder]            load filings already saved on disk
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import collect, sync
from .graph import build as graph
from .ingest.pipeline import ingest_filing, read_filing
from .ingest.private import add_document
from .models.embed import LocalEmbedder
from .retrieve.hybrid import search
from .sources import sec
from .store import db

FILINGS = Path("sandbox_engine/data")
_CONNECTIONS_SHOWN = 40


def _say(message: str) -> None:
    print(f"  {message}", file=sys.stderr, flush=True)


def _ask(conn, embedder, ticker: str, question: str, find_pdfs: bool) -> int:
    try:
        company = sync.find_company(conn, ticker)
    except sec.SecError as exc:
        print(exc, file=sys.stderr)
        return 1
    try:
        sync.sync(conn, company, question, embedder, _say)
    except sec.SecError as exc:  # answer from what is stored, but say it may be out of date
        _say(f"could not check SEC, using stored data only: {exc}")
    if find_pdfs:
        collect.find_and_add(conn, company, question, embedder, _say)

    hits = search(conn, company.cik, question, embedder=embedder)
    if not hits:
        print(f"No stored document of {company.name} answers this.")
    for hit in hits:
        where = {"private": "your document", "web": "web PDF"}.get(hit.source, f"{hit.form} filed {hit.filed}")
        print(f"\n[{hit.tag}] {hit.provenance} · {company.ticker} {where}, {hit.section}")
        print(" ".join(hit.text.split())[:500])
        print(hit.url or hit.document)

    if sync.topic_of(question) == "governance":
        found = graph.connections(conn, company.cik)
        if found:
            print(f"\nConnections stated in SEC ownership forms ({len(found)}):")
        for link in found[:_CONNECTIONS_SHOWN]:
            role = link.relation.replace("_", " ").lower()
            title = f" ({link.title})" if link.title else ""
            print(f"  {link.person} — {role} {link.company}{title}, as of {link.filed}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("setup", help="create the database and download the embedding model")
    ask = commands.add_parser("ask", help="ask about one company")
    ask.add_argument("ticker")
    ask.add_argument("question")
    ask.add_argument("--find", action="store_true", help="also look for new PDFs on the web first")
    find = commands.add_parser("find", help="find openly published PDFs and store them")
    find.add_argument("ticker")
    find.add_argument("topic", nargs="?", default="annual report")
    add = commands.add_parser("add", help="add your own documents, or PDF links, for a company")
    add.add_argument("ticker")
    add.add_argument("files", nargs="+", help="file paths or https links to PDFs")
    commands.add_parser("ingest", help="load saved filings").add_argument(
        "folder", nargs="?", type=Path, default=FILINGS)
    args = parser.parse_args(argv)

    try:
        conn = db.connect()
    except db.Unavailable as exc:
        print(exc, file=sys.stderr)
        return 1
    with conn:
        db.ensure_schema(conn)
        embedder = LocalEmbedder()
        if args.command == "setup":
            embedder.embed_query("ready")
            print("The database and the embedding model are ready.")
            return 0
        if args.command == "ask":
            return _ask(conn, embedder, args.ticker, args.question, args.find)

        failed = 0
        if args.command in ("add", "find"):
            try:
                company = sync.find_company(conn, args.ticker)
            except sec.SecError as exc:
                print(exc, file=sys.stderr)
                return 1
        if args.command == "find":
            added = collect.find_and_add(conn, company, args.topic, embedder, _say)
            print(f"{added} new PDFs stored for {company.name}.")
            return 0
        if args.command == "add":
            paths = args.files

            def load(item: str) -> int:
                if item.startswith("https://"):
                    return collect.add_url(conn, company, item, embedder)
                return add_document(conn, company, Path(item), embedder)
        else:
            paths = sorted(args.folder.rglob("*.htm"))
            load = lambda path: ingest_filing(conn, read_filing(path), embedder)  # noqa: E731
            if not paths:
                print(f"no .htm filings under {args.folder}", file=sys.stderr)
                return 1
        for path in paths:
            try:
                written = load(path)
            except Exception as exc:  # one unreadable file must not stop the rest; it is reported
                failed += 1
                print(f"skipped {path}: {exc}", file=sys.stderr)
                continue
            print(f"{written:5d} new chunks  {path}", flush=True)
        return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
