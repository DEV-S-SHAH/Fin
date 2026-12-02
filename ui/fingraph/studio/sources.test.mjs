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
