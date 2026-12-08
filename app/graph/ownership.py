"""Read SEC Forms 3, 4 and 5: who is a director, officer or large owner of which company.

These are structured XML filed by the people themselves, so every link in the
graph is stated by a filing; no model guesses a connection.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass

FORMS = {"3", "4", "5", "3/A", "4/A", "5/A"}


@dataclass(frozen=True)
class Link:
    person_cik: str
    person: str
    kind: str  # "person" | "entity"
    company_cik: str
    company: str
    relation: str  # "DIRECTOR_OF" | "OFFICER_OF" | "OWNS_10PCT_OF"
    title: str


def _text(node: ET.Element, path: str) -> str:
    return (node.findtext(path) or "").strip()


def _yes(node: ET.Element, path: str) -> bool:
    return _text(node, path).lower() in ("1", "true")


def parse(xml: bytes) -> list[Link]:
    if b"<!DOCTYPE" in xml:
        raise ValueError("ownership document declares a DTD")
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise ValueError(f"not ownership XML: {exc}") from exc
    company_cik = _text(root, "issuer/issuerCik").zfill(10)
    company = _text(root, "issuer/issuerName")
    links: list[Link] = []
    for owner in root.findall("reportingOwner"):
        cik = _text(owner, "reportingOwnerId/rptOwnerCik").zfill(10)
        name = _text(owner, "reportingOwnerId/rptOwnerName")
        rel = "reportingOwnerRelationship/"
        held = [relation for flag, relation in (("isDirector", "DIRECTOR_OF"), ("isOfficer", "OFFICER_OF"),
                                                ("isTenPercentOwner", "OWNS_10PCT_OF"))
                if _yes(owner, rel + flag)]
        kind = "person" if {"DIRECTOR_OF", "OFFICER_OF"} & set(held) else "entity"
        title = _text(owner, rel + "officerTitle")
        links.extend(Link(cik, name, kind, company_cik, company, r, title if r == "OFFICER_OF" else "")
                     for r in held)
    return links
