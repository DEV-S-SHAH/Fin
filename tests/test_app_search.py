"""Rebuild, boundary 4: ingest filings into PostgreSQL, retrieve evidence for one company.

Uses ``FINRAG_DSN`` or the private database; skipped if neither can start. The embedder is
a small fake, so no model download is needed.
"""

from datetime import date

import pytest

pytest.importorskip("psycopg")

from app.ingest.pipeline import Filing, ingest_filing  # noqa: E402
from app.retrieve.hybrid import search  # noqa: E402
from app.store import db  # noqa: E402

AAPL, MSFT = "0000320193", "0000789019"
CONCEPTS = [("revenue", "sales", "turnover"), ("tariff", "duty"), ("cloud", "azure"), ("employee", "staff")]


class ConceptEmbedder:
    """Synonyms share a dimension: enough to tell meaning-search from word-search."""

    name, dim = "fake-concepts", 384

    def count_tokens(self, text):
        return len(text.split())

    def embed_documents(self, texts):
        # The first line is the company/form/section prefix, which this fake ignores.
        return [self.embed_query(t.split("\n", 1)[-1]) for t in texts]

    def embed_query(self, text):
        low = text.lower()
        vector = [float(any(w in low for w in group)) for group in CONCEPTS]
        return vector + [0.01] * (self.dim - len(vector))


def filing(cik, ticker, name, body, path):
    return Filing(cik=cik, ticker=ticker, company=name, form="10-K", filed=date(2026, 1, 30), path=path,
                  html=body)


@pytest.fixture()
def conn():
    try:
        connection = db.connect(schema="finrag_test")
    except db.Unavailable as exc:
        pytest.skip(str(exc))
    db.reset_schema(connection, "finrag_test")
    yield connection
    connection.close()


@pytest.fixture()
def loaded(conn):
    embedder = ConceptEmbedder()
    ingest_filing(conn, filing(AAPL, "AAPL", "Apple Inc.",
                               "<div>Item 7. MD&A</div><p>Net sales rose on services.</p>"
                               "<div>Item 1A. Risks</div><p>A new tariff could raise component costs.</p>",
                               "a.htm"), embedder)
    ingest_filing(conn, filing(MSFT, "MSFT", "Microsoft Corp",
                               "<div>Item 7. MD&A</div><p>Azure cloud revenue grew.</p>", "m.htm"), embedder)
    return conn, embedder


def test_meaning_search_finds_a_passage_that_shares_no_word(loaded):
    conn, embedder = loaded
    hits = search(conn, AAPL, "turnover", embedder=embedder, k=1)
    assert "Net sales rose" in hits[0].text
    assert hits[0].matched_by == ("meaning",)


def test_keyword_and_meaning_agreement_ranks_first(loaded):
    conn, embedder = loaded
    top = search(conn, AAPL, "How would a tariff affect costs?", embedder=embedder)[0]
    assert top.section == "Item 1A"
    assert top.matched_by == ("keyword", "meaning")


def test_another_companys_better_match_is_never_returned(loaded):
    conn, embedder = loaded
    hits = search(conn, AAPL, "Azure cloud revenue", embedder=embedder, k=10)
    assert hits and {h.cik for h in hits} == {AAPL}


def test_a_company_with_no_filings_returns_nothing(loaded):
    conn, embedder = loaded
    assert search(conn, "0001318605", "revenue", embedder=embedder) == []


def test_a_search_must_name_a_company(loaded):
    conn, embedder = loaded
    with pytest.raises(ValueError):
        search(conn, "", "revenue", embedder=embedder)


def test_every_hit_carries_its_source(loaded):
    conn, embedder = loaded
    hit = search(conn, MSFT, "cloud", embedder=embedder)[0]
    assert (hit.ticker, hit.form, hit.filed, hit.document) == ("MSFT", "10-K", date(2026, 1, 30), "m.htm")


def test_ingesting_twice_adds_nothing_and_a_changed_file_replaces(loaded):
    conn, embedder = loaded
    same = filing(MSFT, "MSFT", "Microsoft Corp", "<div>Item 7. MD&A</div><p>Azure cloud revenue grew.</p>", "m.htm")
    assert ingest_filing(conn, same, embedder) == 0
    changed = filing(MSFT, "MSFT", "Microsoft Corp", "<p>Staff numbers fell.</p>", "m.htm")
    assert ingest_filing(conn, changed, embedder) == 1
    assert [h.text for h in search(conn, MSFT, "cloud staff", embedder=embedder, k=10)] == ["Staff numbers fell."]


def test_the_same_document_from_another_folder_is_not_stored_twice(loaded):
    conn, embedder = loaded
    moved = filing(MSFT, "MSFT", "Microsoft Corp", "<div>Item 7. MD&A</div><p>Azure cloud revenue grew.</p>",
                   "/elsewhere/m.htm")
    assert ingest_filing(conn, moved, embedder) == 0
    assert len(search(conn, MSFT, "cloud", embedder=embedder, k=10)) == 1


def test_a_filing_with_no_text_is_an_error_not_an_empty_load(conn):
    with pytest.raises(ValueError):
        ingest_filing(conn, filing(MSFT, "MSFT", "Microsoft Corp", "<html></html>", "e.htm"), ConceptEmbedder())


def test_retrieval_assigns_each_hit_a_tag_and_provenance(loaded):
    conn, embedder = loaded
    hits = search(conn, AAPL, "sales", embedder=embedder)
    assert [h.tag for h in hits] == ["E1", "E2"]
    assert {h.provenance for h in hits} == {"STATED"}
