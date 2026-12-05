"""One interface decides scope: pin, names, intents and the several-issuers rule.

Every test injects its resolver. None touches the process-global default or
patches a private function, which is what the seam is for.
"""
import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from sandbox_engine import company_resolver
from sandbox_engine.company_resolver import CompanyIndex, CompanyRecord, InMemoryResolver, Resolver
from sandbox_engine.router import EntityRoute
from sandbox_engine.scope import ScopeDecision, decide_scope

_FIXTURE = Path(__file__).parent / "fixtures" / "company_tickers_sample.json"


@pytest.fixture(autouse=True)
def _no_global_resolver(monkeypatch):
    def boom():
        raise AssertionError("scope must use the injected resolver, not the process-global one")

    monkeypatch.setattr(company_resolver, "get_default_resolver", boom)


@pytest.fixture
def resolver() -> InMemoryResolver:
    index = CompanyIndex.from_sec_payload(json.loads(_FIXTURE.read_text()))
    return InMemoryResolver(index.records)


def _kg(present: set[str]):
    kg = MagicMock()
    kg.has_company.side_effect = lambda t: t in present
    del kg.execute
    return kg


def test_both_adapters_satisfy_the_port(resolver):
    assert isinstance(resolver, Resolver)
    assert isinstance(company_resolver.CompanyResolver(index=resolver.index), Resolver)


def test_a_named_company_in_the_graph_is_known(resolver):
    d = decide_scope("What was Apple's revenue in 2024?", _kg({"AAPL"}), resolver=resolver)
    assert isinstance(d, ScopeDecision) and d.intent is None
    assert (d.routing.route, d.routing.ticker) == (EntityRoute.KNOWN, "AAPL")
    assert d.routing.fiscal_year == 2024 and not d.multi_company and not d.pinned


def test_a_pin_decides_the_issuer_whatever_else_the_question_names(resolver):
    d = decide_scope("How does it compete with Microsoft?", _kg({"AAPL"}), "aapl", resolver=resolver)
    assert d.pinned and d.routing.ticker == "AAPL" and not d.multi_company


def test_an_unknown_pin_fails_closed(resolver):
    d = decide_scope("What is Apple's revenue?", _kg({"AAPL"}), "ZZZZ", resolver=resolver)
    assert d.routing.route is EntityRoute.AMBIGUOUS and d.routing.ticker is None


def test_several_issuers_without_a_pin_is_flagged_once(resolver):
    d = decide_scope("Compare Apple and Microsoft revenue", _kg({"AAPL", "MSFT"}), resolver=resolver)
    assert d.multi_company and len(d.companies) >= 2


def test_a_greeting_is_answered_without_routing(resolver):
    d = decide_scope("hello", _kg(set()), resolver=resolver)
    assert d.intent is not None and d.intent.kind == "greeting" and d.routing is None


def test_a_pin_keeps_only_scope_safe_intents(resolver):
    assert decide_scope("hello", _kg(set()), "AAPL", resolver=resolver).intent.kind == "greeting"
    d = decide_scope("What is a P/E ratio?", _kg({"AAPL"}), "AAPL", resolver=resolver)
    assert d.intent is None and d.routing.ticker == "AAPL"


def test_a_question_naming_nobody_is_ambiguous(resolver):
    d = decide_scope("blue", _kg(set()), resolver=resolver)
    assert d.routing.route is EntityRoute.AMBIGUOUS and not d.companies


def test_in_memory_adapter_never_reaches_edgar():
    r = InMemoryResolver([CompanyRecord(cik="0000000001", name="Acme Corp", tickers=("ACME",))])
    assert r.resolve("Zorblax Holdings").kind == "private_unlisted"
    assert r.resolve("Acme Corp").ticker == "ACME"
