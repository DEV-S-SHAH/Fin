"""Build one company's part of the graph on demand, and read its connections back."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Callable

from ..sources import sec
from ..store.db import Store
from . import ownership

_YEARS = 3
_COMPANY_FORMS = 60  # newest ownership forms of the company
_DIRECTORS = 15
_FORMS_PER_DIRECTOR = 8  # to find the other boards a director sits on


@dataclass(frozen=True)
class Connection:
    person: str
    relation: str
    title: str
    company_cik: str
    company: str
    filed: date
    url: str


def _store(store: Store, link: ownership.Link, filed: date, url: str) -> None:
    for cik, kind, name in ((link.person_cik, link.kind, link.person),
                            (link.company_cik, "company", link.company)):
        if not store.rows("SELECT 1 FROM node WHERE cik = ?", (cik,)):
            store.put("node", {"cik": cik, "kind": kind, "name": name})
    store.link({"src": link.person_cik, "dst": link.company_cik, "relation": link.relation,
                "title": link.title, "filed": filed.isoformat(), "url": url})


def _read(store: Store, filer: str, refs: list[sec.FilingRef],
          report: Callable[[str], None]) -> tuple[list[ownership.Link], int]:
    links: list[ownership.Link] = []
    failed = 0
    for ref in refs:
        url = ref.url(filer)
        try:
            found = ownership.parse(sec.fetch(url))
        except (sec.SecError, ValueError) as exc:
            failed += 1
            report(f"skipped ownership form {ref.accession}: {exc}")
            continue
        for link in found:
            _store(store, link, ref.filed, url)
        links.extend(found)
    return links, failed


def build(store: Store, cik: str, index: list[sec.FilingRef], report: Callable[[str], None]) -> bool:
    """Add the company's directors, officers and their other boards. False if anything was missed."""
    since = date.today() - timedelta(days=365 * _YEARS)

    def recent(refs: list[sec.FilingRef], limit: int) -> list[sec.FilingRef]:
        return [r for r in refs if r.form in ownership.FORMS and r.filed >= since
                and r.document.endswith(".xml")][:limit]

    report("reading who the directors and officers are")
    links, failed = _read(store, cik, recent(index, _COMPANY_FORMS), report)
    directors = list(dict.fromkeys(
        link.person_cik for link in links if link.company_cik == cik and link.relation == "DIRECTOR_OF"))
    report(f"checking the other boards of {len(directors[:_DIRECTORS])} directors")
    for person in directors[:_DIRECTORS]:
        try:
            theirs = sec.filings(person)
        except sec.SecError as exc:
            failed += 1
            report(f"skipped a director: {exc}")
            continue
        failed += _read(store, person, recent(theirs, _FORMS_PER_DIRECTOR), report)[1]
    return failed == 0


def connections(store: Store, cik: str) -> list[Connection]:
    """Two hops: everyone linked to the company, then every other company they are linked to."""
    rows = store.rows(
        "WITH people AS (SELECT DISTINCT src FROM edge WHERE dst = :cik) "
        "SELECT p.name, e.relation, e.title, c.cik, c.name, e.filed, e.url "
        "FROM edge e JOIN people USING (src) JOIN node p ON p.cik = e.src JOIN node c ON c.cik = e.dst "
        "ORDER BY (e.dst <> :cik), p.name, c.name, e.relation",
        {"cik": cik},
    )
    return [Connection(*row[:5], date.fromisoformat(row[5]), row[6]) for row in rows]
