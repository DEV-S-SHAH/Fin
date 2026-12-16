"""Cold-start sources: Wikipedia as EXTERNAL proof, the source pack, the size-capped cache, prospectus passages."""
from __future__ import annotations

import json
import os
import time

from sandbox_engine import coldstart_sources, wikipedia_source
from sandbox_engine.answer_outcome import sources_for
from sandbox_engine.cache_budget import DiskCache, trim
from sandbox_engine.filing_passages import rank_passages, read_passages
from sandbox_engine.provenance import EXTERNAL
from sandbox_engine.ssrf import DEFAULT_CONFIG, validate_url


def _page(title, extract="A cloud data company.", kind="standard"):
    return json.dumps({"type": kind, "title": title, "extract": extract,
                       "content_urls": {"desktop": {"page": f"https://en.wikipedia.org/wiki/{title.replace(' ', '_')}"}}}).encode()


class _NotFound(Exception):
    code = 404


def test_wikipedia_is_on_the_allow_list_and_nothing_else_new():
    assert validate_url("https://en.wikipedia.org/api/rest_v1/page/summary/X", DEFAULT_CONFIG)[0]
    assert not validate_url("https://evil.example/x", DEFAULT_CONFIG)[0]


def test_title_candidates_strip_suffix_and_case():
    assert wikipedia_source.title_candidates("SNOWFLAKE INC.")[0] == "Snowflake"


def test_summary_found_and_cached_including_a_miss(tmp_path):
    calls = []

    def get(url, timeout):
        calls.append(url)
        if url.endswith("/Snowflake"):
            return _page("Snowflake Inc.")
        raise _NotFound()

    cache = DiskCache(tmp_path)
    doc = wikipedia_source.fetch_summary("SNOWFLAKE INC.", cache=cache, get=get)
    assert doc["url"] == "https://en.wikipedia.org/wiki/Snowflake_Inc." and doc["extract"]
    n = len(calls)
    assert wikipedia_source.fetch_summary("SNOWFLAKE INC.", cache=cache, get=get) == doc
    assert len(calls) == n  # second ask is served from disk


def test_namesake_and_disambiguation_pages_are_refused(tmp_path):
    assert wikipedia_source.fetch_summary("Acme Corp", get=lambda u, t: _page("Road Runner")) is None
    assert wikipedia_source.fetch_summary("Acme Corp", get=lambda u, t: _page("Acme", kind="disambiguation")) is None


def test_outage_is_not_cached_as_a_miss(tmp_path):
    cache = DiskCache(tmp_path)

    def down(url, timeout):
        raise TimeoutError("slow")

    assert wikipedia_source.fetch_summary("Acme Corp", cache=cache, get=down) is None
    assert list(tmp_path.glob("*.bin")) == []


def test_trim_evicts_least_recently_used_first(tmp_path):
    cache = DiskCache(tmp_path, max_bytes=250)
    for i, name in enumerate("abc"):
        cache.put("document", name, b"x" * 100)
        os.utime(cache.path("document", name), (1000 + i, 1000 + i))
    cache.get("document", "a")  # a read refreshes it
    time.sleep(0.01)
    assert trim(tmp_path, 250) >= 100
    assert cache.get("document", "a") is not None
    assert cache.get("document", "b") is None


def test_source_pack_lists_filings_xbrl_and_wikipedia_as_external(tmp_path, monkeypatch):
    monkeypatch.setattr(coldstart_sources, "_cache", DiskCache(tmp_path))
    sub = json.dumps({"cik": "1640147", "name": "Snowflake Inc.", "filings": {"recent": {
        "form": ["10-K"], "accessionNumber": ["0001640147-25-000001"], "filingDate": ["2025-03-01"],
        "reportDate": ["2025-01-31"], "primaryDocument": ["x.htm"]}}}).encode()
    pack = coldstart_sources.start("SNOW", "Snowflake Inc.", "1640147",
                                   sec_get=lambda u, t: sub, wiki_get=lambda u, t: _page("Snowflake Inc.")).result(5)
    kinds = {i["kind"] for i in pack.items}
    assert kinds == {"sec-filing", "sec-xbrl", "wikipedia"}
    assert any("0001640147-25-000001" in i["url"] for i in pack.items)
    (ref,) = pack.evidence(7)
    assert ref.tag == "E7" and ref.provenance == EXTERNAL
    (src,) = sources_for([ref], ["E7"])
    assert src["kind"] == "web" and src["url"].startswith("https://en.wikipedia.org/")


def test_pack_without_wikipedia_still_lists_filings(tmp_path, monkeypatch):
    monkeypatch.setattr(coldstart_sources, "_cache", DiskCache(tmp_path))

    def down(url, timeout):
        raise TimeoutError

    pack = coldstart_sources.start("SNOW", "Snowflake Inc.", "1640147", sec_get=down, wiki_get=down).result(5)
    assert pack.evidence(1) == [] and {i["kind"] for i in pack.items} == {"sec-xbrl"}


def _prospectus():
    body = lambda t: "<p>" + (t + " ") * 30 + "</p>"
    return ("<div>Risk Factors</div><div>12</div><div>Risk Factors</div>"
            + body("Our risks include cyberattacks on our models and intense competition.")
            + "<div>Business</div>" + body("We build AI systems for enterprises.")
            + "<div>Use of Proceeds</div>" + body("Proceeds fund compute."))


def test_prospectus_is_read_by_heading_not_item_number():
    passages = read_passages(_prospectus(), "424B4")
    assert {p.section for p in passages} >= {"Risk Factors", "Business"}
    ranked = rank_passages(passages, "What are the main risk factors?", limit=2)
    assert ranked and ranked[0].section == "Risk Factors"


def test_an_article_that_is_not_about_a_business_is_not_the_company():
    def get(url, timeout):
        fruit = url.endswith("/Apple")
        return json.dumps({
            "type": "standard", "title": "Apple" if fruit else "Apple Inc.",
            "extract": "An apple is a round fruit." if fruit else "Apple Inc. is a technology company.",
            "content_urls": {"desktop": {"page": "https://en.wikipedia.org/wiki/Apple"}},
        }).encode()

    assert wikipedia_source.fetch_summary("Apple Inc.", get=get)["title"] == "Apple Inc."
