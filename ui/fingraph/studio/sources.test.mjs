// Run: node --test ui/fingraph/studio/sources.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { groupSources, hostOf } from "./sources.js";

const filing = (tag, quote, extra = {}) => ({
  tag, kind: "filing", quote, ticker: "PLTR", form: "10-K", filing_date: "2026-02-17",
  section: "ITEM 1. BUSINESS", cite: "PLTR, 10-K, filed 2026-02-17, ITEM 1. BUSINESS",
  url: "https://www.sec.gov/Archives/edgar/data/1321655/000132165526000011/0001321655-26-000011-index.htm",
  ...extra,
});

test("quotes from one filing become one source, with every tag and quote kept", () => {
  const cards = groupSources([filing("E3", "We build software."), filing("E4", "Founded in 2003.")]);
  assert.equal(cards.length, 1);
  assert.equal(cards[0].title, "PLTR 10-K");
  assert.equal(cards[0].host, "sec.gov");
  assert.equal(cards[0].icon, "https://www.sec.gov/favicon.ico");
  assert.deepEqual(cards[0].tags, ["E3", "E4"]);
  assert.deepEqual(cards[0].quotes.map((q) => q.text), ["We build software.", "Founded in 2003."]);
  assert.match(cards[0].subtitle, /2026-02-17/);
  assert.match(cards[0].subtitle, /Item 1\. Business/);
});

test("different filings stay separate, in the order first cited", () => {
  const other = filing("E5", "Q1 text.", { form: "10-Q", url: "https://www.sec.gov/other-index.htm" });
  const cards = groupSources([filing("E3", "a"), other, filing("E4", "b")]);
  assert.deepEqual(cards.map((c) => c.title), ["PLTR 10-K", "PLTR 10-Q"]);
  assert.deepEqual(cards[0].tags, ["E3", "E4"]);
});

test("a filing with no link is still a source, without a logo it cannot vouch for", () => {
  const [card] = groupSources([filing("E1", "x", { url: "" })]);
  assert.equal(card.url, "");
  assert.equal(card.icon, "");
  assert.equal(card.title, "PLTR 10-K");
});

test("registry and web profile sources carry their own site", () => {
  const cards = groupSources([
    { kind: "sec", label: "SEC EDGAR — company submissions (data.sec.gov)", detail: "CIK 0001321655",
      url: "https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK=0001321655" },
    { kind: "web", label: "Yahoo Finance — company profile", detail: "PLTR",
      url: "https://finance.yahoo.com/quote/PLTR" },
  ]);
  assert.deepEqual(cards.map((c) => c.host), ["sec.gov", "finance.yahoo.com"]);
  assert.equal(cards[1].title, "Yahoo Finance");
  assert.equal(cards[1].subtitle, "company profile · PLTR");
});

test("glossary, catalogue and model answers are FinGraph's own, with no link or logo", () => {
  const [card] = groupSources([{ kind: "glossary", label: "FinGraph financial glossary", detail: "EBITDA" }]);
  assert.equal(card.internal, true);
  assert.equal(card.url, "");
  assert.equal(card.icon, "");
  assert.equal(card.title, "FinGraph financial glossary");
});

test("only http(s) links are followed", () => {
  const [card] = groupSources([filing("E1", "x", { url: "javascript:alert(1)" })]);
  assert.equal(card.url, "");
  assert.equal(hostOf("javascript:alert(1)"), "");
  assert.equal(hostOf("https://www.sec.gov/x"), "sec.gov");
  assert.equal(hostOf(""), "");
  assert.deepEqual(groupSources(null), []);
});

import { provenanceSummary, formLabel, isReported } from "./sources.js";

test("a filing source carries its form name and reporting period", () => {
  const [card] = groupSources([filing("E1", "x", { fiscal_year: "2025", fiscal_period: "FY" })]);
  assert.equal(card.formLabel, "Annual report");
  assert.equal(card.period, "FY2025");
  assert.equal(card.filed, "2026-02-17");
  const [q] = groupSources([filing("E2", "y", { form: "10-Q", fiscal_year: "2025", fiscal_period: "Q3" })]);
  assert.equal(q.period, "Q3 FY2025");
  assert.equal(formLabel("zzz"), "ZZZ");
});

test("reported means STATED; derived and inferred are worked out", () => {
  assert.equal(isReported("STATED"), true);
  assert.equal(isReported("DERIVED"), false);
});

test("provenance summary tells the four kinds of answer apart", () => {
  const one = groupSources([filing("E1", "a")]);
  const two = groupSources([filing("E1", "a"), filing("E2", "b", { form: "10-Q", url: "https://www.sec.gov/q-index.htm" })]);
  assert.equal(provenanceSummary({ route: "GENERAL" }, []).kind, "general");
  assert.equal(provenanceSummary({ route: "KNOWN", provenance_mix: { STATED: 2 } }, one).kind, "filing");
  assert.equal(provenanceSummary({ route: "KNOWN", provenance_mix: { STATED: 2 } }, two).kind, "multi");
  const calc = provenanceSummary({ route: "KNOWN", provenance_mix: { STATED: 2, DERIVED: 1 } }, two);
  assert.equal(calc.kind, "calculated");
  assert.equal(calc.docs, 2);
  assert.equal(calc.calculated, 1);
});

test("a graph answer that cited no filing is not presented as filing-based", () => {
  assert.equal(provenanceSummary({ route: "KNOWN", provenance_mix: {} }, []).kind, "general");
});

import { chipName } from "./sources.js";

test("a source chip is named by ticker, form and short year", () => {
  const name = (extra) => chipName(groupSources([filing("E1", "x", extra)])[0]);
  assert.equal(name({ fiscal_year: "2025", fiscal_period: "FY" }), "PLTR 10-K FY25");
  assert.equal(name({ form: "10-Q", fiscal_year: "2025", fiscal_period: "Q3" }), "PLTR 10-Q Q3 FY25");
  assert.equal(name({ period_end: "2025-09-27" }), "PLTR 10-K 2025-09-27");
  assert.equal(name({}), "PLTR 10-K");
});

import { relatedCard } from "./sources.js";

test("a story hosted on Yahoo is shown as its publisher; the quote page as Yahoo", () => {
  const story = relatedCard({ kind: "news", publisher: "Reuters", title: "t", date: "2026-12-01", url: "https://finance.yahoo.com/news/a" });
  assert.equal(story.icon, "https://www.reuters.com/favicon.ico");
  const unknown = relatedCard({ kind: "news", publisher: "Some Blog", url: "https://finance.yahoo.com/news/b" });
  assert.equal(unknown.icon, "");
  assert.equal(story.meta, "Reuters · 2026-12-01");
  const quote = relatedCard({ kind: "quote", publisher: "Yahoo Finance", url: "https://finance.yahoo.com/quote/AAPL" });
  assert.equal(quote.icon, "https://finance.yahoo.com/favicon.ico");
  assert.equal(relatedCard({ url: "javascript:alert(1)" }).url, "");
});
