"""The engine's graph in PostgreSQL answers the same queries as the LadybugDB one.

Both are loaded from one staging spill of committed filings, and every query goes
through ``KnowledgeGraph``, as the server's do. LadybugDB is the reference.

Skips when PostgreSQL is not installed (``pip install -r app/requirements.txt``).
"""

from dataclasses import replace
from pathlib import Path

import pytest

pytest.importorskip("psycopg")
pytest.importorskip("pixeltable_pgserver")

from sandbox_engine import __main__, answering, catalogue, cypher_sql, graph_store, pg_graph  # noqa: E402
from sandbox_engine.buffer import StageBuffer  # noqa: E402
from sandbox_engine.config import Paths  # noqa: E402
from sandbox_engine.ingestion import apply_ufgs  # noqa: E402
from sandbox_engine.loader import BulkLoader  # noqa: E402
from sandbox_engine.parser import FilingParser  # noqa: E402
from ui.fingraph.financial_summary import build_summary  # noqa: E402

DATA = Path(__file__).resolve().parent.parent / "sandbox_engine" / "data"


def _filings() -> list[Path]:
    """One of each form for two issuers: enough for every edge and for isolation."""
    chosen = []
    for company in ("apple", "microsoft"):
        for form in ("10k", "10q", "8k"):
            chosen.append(sorted((DATA / company).glob(f"*/{form}/*.htm"))[-1])
    return chosen


@pytest.fixture(scope="module")
def staging(tmp_path_factory):
    buffer = StageBuffer(tmp_path_factory.mktemp("staging"))
    parser = FilingParser()
    for path in _filings():
        result = parser.ingest_file(path)
        apply_ufgs(result, path)
        buffer.add_result(result)
    buffer.spill()
    return buffer


@pytest.fixture(scope="module")
def target(tmp_path_factory):
    return pg_graph.PostgresTarget(data_dir=tmp_path_factory.mktemp("pgdata"), schema="engine_test")


@pytest.fixture(scope="module")
def graphs(staging, target, tmp_path_factory):
    path = tmp_path_factory.mktemp("lbug") / "reference.lbug"
    with BulkLoader(path) as loader:
        loader.load(staging)
    pg_graph.load(staging, target)
    reference, postgres = graph_store.KnowledgeGraph(path), graph_store.KnowledgeGraph(target)
    yield reference, postgres
    reference.close()
    postgres.close()


def _both(graphs, cypher, params=None):
    return tuple(graph.execute(cypher, params) for graph in graphs)


def test_companies_read_the_same(graphs):
    expected, actual = _both(graphs, "MATCH (c:Company) RETURN c.ticker, c.name, c.cik ORDER BY c.ticker")
    assert [row[0] for row in expected] == ["AAPL", "MSFT"]
    assert actual == expected


QUESTIONS = (
    "What were Apple's net sales for fiscal year 2025?",
    "What were Apple's net sales in Greater China for fiscal year 2025?",
    "What was Microsoft's net income for fiscal year 2026?",
    "Which 8-K items did Apple disclose?",
    "What risk factors does Apple describe?",
    "What is Microsoft's current market capitalization?",
)


def _views(graph):
    """Every other read the web app makes."""
    graph.stats()
    graph.neighborhood(["AAPL"], hops=2, limit=150)
    catalogue.companies(graph)
    catalogue.recent_filings(graph, "MSFT")
    build_summary(graph, "AAPL")
    for report in graph_store.CANNED_REPORTS:
        graph.execute(report["cypher"])
        graph.execute(*catalogue.scope_to_company(report["cypher"], "AAPL"))


@pytest.fixture
def graph_only(monkeypatch):
    monkeypatch.setenv("RAG_ANSWER_MODE", "graph")


def test_every_query_the_engine_issues_returns_the_same_rows(graphs, graph_only, monkeypatch):
    reference, postgres = graphs
    issued = {}
    read = reference.execute

    def record(cypher, params=None):
        rows = read(cypher, params)
        issued[cypher, repr(params)] = (cypher, params, rows)
        return rows

    monkeypatch.setattr(reference, "execute", record)
    for question in QUESTIONS:
        answering.ask_rag(reference, question)
    _views(reference)

    assert len({cypher for cypher, _, _ in issued.values()}) > 40
    for cypher, params, expected in issued.values():
        # As sets of rows: LadybugDB's own order changes from one build to the next.
        assert sorted(map(repr, postgres.execute(cypher, params))) == sorted(map(repr, expected)), cypher


@pytest.mark.parametrize("question", QUESTIONS)
def test_answers_are_the_same(graphs, graph_only, question):
    expected, actual = (answering.ask_rag(graph, question) for graph in graphs)
    assert (actual["answer"], actual["verdict"]) == (expected["answer"], expected["verdict"])


def test_loading_again_adds_nothing(graphs, staging, target):
    assert not any(pg_graph.load(staging, target)["inserted"].values())


def test_an_unbuilt_graph_is_an_error_not_an_empty_one(target):
    with pytest.raises(pg_graph.Unavailable, match="no graph"):
        graph_store.KnowledgeGraph(replace(target, schema="never_built"))


@pytest.mark.parametrize("cypher", [
    "MATCH (c:Company) DETACH DELETE c",
    "MATCH (c:Company) SET c.name = 'x' RETURN c.name",
    "MATCH (c:Company) RETURN c.no_such_column",
    "MATCH (a:Company)-[*1..3]->(b) RETURN b.id",
    "MATCH (c:Company) RETURN c.ticker; DROP TABLE x",
])
def test_what_cannot_be_translated_raises(cypher):
    with pytest.raises(cypher_sql.Unsupported):
        cypher_sql.translate(cypher)


def test_a_quoted_value_stays_a_value(graphs):
    expected, actual = _both(graphs, "MATCH (c:Company) WHERE c.name CONTAINS '%\\' OR 1=1' RETURN c.ticker")
    assert actual == expected == []


def test_the_setting_selects_postgres(monkeypatch):
    monkeypatch.setenv("FINGRAPH_GRAPH", "postgres")
    assert isinstance(graph_store.resolve_db_path(), pg_graph.PostgresTarget)


def test_the_build_command_loads_postgres_and_passes_the_benchmarks(target, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(pg_graph, "selected", lambda: replace(target, schema="engine_cli"))
    # Every default path inside tmp_path: the command must never reach the real data folder from a test.
    paths = Paths(root=Path(__file__).resolve().parent.parent, db=tmp_path / "unused.lbug",
                  staging=tmp_path / "staging", report=tmp_path / "report.json",
                  registry=tmp_path / "concepts.json")
    monkeypatch.setattr(__main__, "default_paths", lambda _root: paths)
    code = __main__.main([])
    printed = capsys.readouterr()
    assert code == 0, printed.err
    assert "5/5 passed" in printed.out
    assert not paths.db.exists()
    with_graph = graph_store.KnowledgeGraph(replace(target, schema="engine_cli"))
    assert with_graph.has_company("NVDA")
    with_graph.close()


def test_a_misspelt_setting_does_not_fall_back_to_ladybugdb(monkeypatch):
    monkeypatch.setenv("FINGRAPH_GRAPH", "postgresql")
    with pytest.raises(pg_graph.Unavailable, match="FINGRAPH_GRAPH"):
        graph_store.resolve_db_path()


def test_lowercasing_covers_accented_names(graphs):
    # The unused column gives the expression the stored columns' collation.
    expected, actual = _both(graphs, "MATCH (c:Company {ticker: 'AAPL'}) RETURN toLower(coalesce($name, c.name))",
                             {"name": "NESTLÉ ZÜRICH"})
    assert actual == expected == [["nestlé zürich"]]


def test_string_escapes_mean_the_same(graphs):
    expected, actual = _both(graphs, r"MATCH (c:Company {ticker: 'AAPL'}) RETURN 'a\nb\t\'c\\'")
    assert actual == expected == [["a\nb\t'c\\"]]


def test_ordered_rows_come_in_the_same_order(graphs):
    expected, actual = _both(
        graphs, "MATCH (c:Company)-[:SUBMITTED]->(f:Filing) RETURN c.ticker, f.filing_date, f.form_type "
                "ORDER BY c.ticker DESC, f.filing_date, f.form_type")
    assert actual == expected


@pytest.mark.parametrize("cypher", [r"MATCH (c:Company) RETURN '\q'", "MATCH (f:Filing) RETURN avg(f.fiscal_year)"])
def test_what_would_differ_raises(cypher):
    with pytest.raises(cypher_sql.Unsupported):
        cypher_sql.translate(cypher)
