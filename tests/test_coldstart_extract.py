"""Cold-start extraction without a model: faithful, issuer-neutral, verifiable."""

from __future__ import annotations

import json
import re
import unittest

from sandbox_engine.coldstart_extract import ColdStartExtractor, _norm_text
from sandbox_engine.coldstart_rules import extract_rule_based

RIVIAN_TEXT = (
    "We face intense competition from established automakers and new entrants, "
    "which could adversely affect our market position. "
    "We depend on a limited number of suppliers, and supply chain disruption or "
    "component shortages could delay production. "
    "Our battery cells are sourced from Samsung SDI Co., Ltd. and other suppliers "
    "under long-term agreements. "
    "Fluctuations in foreign currency exchange rates may adversely affect our results. "
    "We are subject to oversight by the National Highway Traffic Safety Administration, "
    "and recalls could harm our reputation. "
    "Our vehicles are manufactured in Normal, Illinois, and we plan manufacturing in "
    "Georgia."
)

APPLE_TERMS = re.compile(r"apple|iphone|tsmc|taiwan semiconductor|foxconn|a16", re.I)


class RuleExtractionTests(unittest.TestCase):
    def test_no_client_does_not_return_the_apple_fixture(self):
        payload = ColdStartExtractor().extract_triples(RIVIAN_TEXT, target_ticker="RIVN")
        blob = json.dumps(payload.model_dump())
        self.assertIsNone(APPLE_TERMS.search(blob), blob[:400])
        self.assertEqual(payload.metadata.get("method"), "rules")

    def test_every_quote_is_verbatim(self):
        payload = ColdStartExtractor(verify_quotes=True).extract_triples(RIVIAN_TEXT, target_ticker="RIVN")
        self.assertGreater(len(payload.relationships), 0)
        src = _norm_text(RIVIAN_TEXT)
        for rel in payload.relationships:
            self.assertIn(_norm_text(rel.evidence_quote), src)
        self.assertEqual(payload.metadata.get("unverified_quotes_rejected"), 0)

    def test_finds_topics_regulators_and_named_suppliers(self):
        out = extract_rule_based(RIVIAN_TEXT, "RIVN")
        names = {e["name"] for e in out["entities"]}
        self.assertIn("Competition", names)
        self.assertIn("Foreign Exchange Rates", names)
        self.assertIn("National Highway Traffic Safety Administration", names)
        self.assertTrue(any("Samsung SDI" in n for n in names), names)

    def test_empty_text_is_an_empty_result_not_a_fixture(self):
        payload = ColdStartExtractor().extract_triples("", target_ticker="RIVN")
        self.assertEqual(payload.relationships, [])

    def test_explicit_mock_provider_still_serves_the_fixture(self):
        payload = ColdStartExtractor(provider="mock").extract_triples("x", target_ticker="AAPL")
        self.assertGreater(len(payload.relationships), 0)


class QuoteVerificationTests(unittest.TestCase):
    def test_fabricated_quotes_are_rejected(self):
        llm = json.dumps({
            "entities": [{"id": "c", "name": "RIVN", "entity_type": "Company"},
                         {"id": "s", "name": "Panasonic", "entity_type": "Supplier"},
                         {"id": "r", "name": "Competition", "entity_type": "Risk"}],
            "relationships": [
                {"source_id": "c", "target_id": "s", "relation": "SOURCES_FROM", "confidence": 0.9,
                 "evidence_quote": "We source all battery cells from Panasonic."},
                {"source_id": "c", "target_id": "r", "relation": "HAS_RISK", "confidence": 0.8,
                 "evidence_quote": "We face intense competition from established automakers"},
            ],
        })
        payload = ColdStartExtractor(client=lambda t, k: llm, verify_quotes=True).extract_triples(
            RIVIAN_TEXT, target_ticker="RIVN")
        self.assertEqual([r.relation for r in payload.relationships], ["HAS_RISK"])
        self.assertEqual(payload.metadata["unverified_quotes_rejected"], 1)


if __name__ == "__main__":
    unittest.main()
