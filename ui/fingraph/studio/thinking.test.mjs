// Run: node --test ui/fingraph/studio/thinking.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { planFor, taskTitle, questionGist, progressText, toolCall, parseEvidenceLine, parseLine, foldsOnDone } from "./thinking.js";

test("the known route plans three tasks", () => {
  assert.deepEqual(planFor("KNOWN"), ["routing", "traversal", "synthesis"]);
});

test("a cold start plans the SEC fetch tasks too", () => {
  assert.deepEqual(planFor("COLD_START"),
    ["routing", "fetching", "extraction", "stitching", "traversal", "synthesis"]);
});

test("the server's own stage list wins over the default plan", () => {
  assert.deepEqual(planFor("KNOWN", ["routing", "synthesis"]), ["routing", "synthesis"]);
});

test("task titles name the company once it is known", () => {
  assert.equal(taskTitle("traversal", { ticker: "AAPL" }), "Searching AAPL's filings in the knowledge graph");
  assert.equal(taskTitle("traversal", {}), "Searching the knowledge graph");
  assert.equal(taskTitle("routing", { ticker: "AAPL" }), "Understanding the question");
});

test("unknown stages fall back to their key", () => {
  assert.equal(taskTitle("mystery", {}), "mystery");
});

test("the question gist is quoted and trimmed to one short line", () => {
  assert.equal(questionGist("  What was Apple's\n revenue?  "), "“What was Apple's revenue?”");
  const long = questionGist("a".repeat(200));
  assert.ok(long.length <= 82, long);
  assert.ok(long.endsWith("…”"));
  assert.equal(questionGist(""), "");
});

test("progress reads as tasks done out of planned", () => {
  assert.equal(progressText(1, 3), "1/3");
  assert.equal(progressText(0, 0), "");
});

test("a direct answer plans no graph search", () => {
  assert.deepEqual(planFor("GENERAL"), ["routing", "synthesis"]);
  assert.equal(taskTitle("synthesis", { route: "GENERAL" }), "Answering directly — no graph search needed");
});

test("stages read as tool calls, naming the company once it is known", () => {
  assert.deepEqual(toolCall("traversal", { ticker: "AAPL" }),
    { name: "Search", args: "AAPL's filings in the knowledge graph" });
  assert.deepEqual(toolCall("traversal", {}), { name: "Search", args: "the knowledge graph" });
  assert.deepEqual(toolCall("routing", { question: "What is EBITDA?" }),
    { name: "Route", args: "“What is EBITDA?”" });
  assert.equal(toolCall("synthesis", { route: "GENERAL" }).name, "Answer");
  assert.equal(toolCall("synthesis", { route: "KNOWN" }).name, "Write");
  assert.equal(toolCall("fetching", { ticker: "COST" }).args, "SEC EDGAR · COST's latest filing");
  assert.deepEqual(toolCall("mystery", {}), { name: "mystery", args: "" });
});

test("a routing line splits into route and issuer", () => {
  assert.deepEqual(parseLine("KNOWN · AAPL (Apple Inc.)"),
    { kind: "route", route: "KNOWN", text: "AAPL (Apple Inc.)" });
  assert.equal(parseLine("COLD_START · COST").route, "COLD_START");
});

test("a retrieval summary becomes labelled metrics", () => {
  assert.deepEqual(parseLine("40 entities · 46 relationships · 40 evidence lines"), {
    kind: "stats",
    stats: [
      { value: "40", label: "entities" },
      { value: "46", label: "relationships" },
      { value: "40", label: "evidence lines" },
    ],
  });
});

test("the model line names the model, its provider and the evidence size", () => {
  assert.deepEqual(
    parseLine("Model: nvidia/nemotron-3-ultra-550b-a55b (nvidia) · 17,999 characters of evidence"),
    { kind: "model", model: "nvidia/nemotron-3-ultra-550b-a55b", provider: "nvidia",
      note: "17,999 characters of evidence" });
  assert.deepEqual(parseLine("Model: gpt-x"), { kind: "model", model: "gpt-x", provider: "", note: "" });
});

test("a truncation marker and anything else stay as text", () => {
  assert.deepEqual(parseLine("… +36 more evidence lines"), { kind: "more", text: "+36 more evidence lines" });
  assert.deepEqual(parseLine("Fact resolver: no exact reported figure answers this"),
    { kind: "text", text: "Fact resolver: no exact reported figure answers this" });
});

test("an evidence line splits into tag, provenance, title, fact and source", () => {
  const line = "[E5] STATED · Net Sales (3M-2026-06-27) — Statement: income_statement; value=109,417.00 USD  ⟵ AAPL, 10-Q FY2026 (Q3), filed 2026-07-31";
  assert.deepEqual(parseEvidenceLine(line), {
    tag: "E5",
    provenance: "STATED",
    title: "Net Sales (3M-2026-06-27)",
    fact: "Statement: income_statement; value=109,417.00 USD",
    source: "AAPL, 10-Q FY2026 (Q3), filed 2026-07-31",
  });
});

test("a clipped evidence line with no source or fact still parses", () => {
  assert.deepEqual(parseEvidenceLine("[E2] DERIVED · 10-Q FY2026 (Q3) — Form 10-Q, Fiscal Year 2026 ⟵ AAPL, 10-Q FY2026 (Q3), fi…"), {
    tag: "E2", provenance: "DERIVED", title: "10-Q FY2026 (Q3)",
    fact: "Form 10-Q, Fiscal Year 2026", source: "AAPL, 10-Q FY2026 (Q3), fi…",
  });
  assert.deepEqual(parseEvidenceLine("[E1] STATED · Apple Inc"), {
    tag: "E1", provenance: "STATED", title: "Apple Inc", fact: "", source: "",
  });
});

test("lines that are not evidence are left alone", () => {
  assert.equal(parseEvidenceLine("40 entities · 46 relationships · 40 evidence lines"), null);
  assert.equal(parseEvidenceLine("… +36 more evidence lines"), null);
});

test("a clean run folds once answered; one that needs attention stays open", () => {
  assert.equal(foldsOnDone({ verdict: "SUPPORTED" }), true);
  assert.equal(foldsOnDone({ verdict: "QUALIFIED" }), true);
  assert.equal(foldsOnDone({ verdict: "REFUSED" }), false);
  assert.equal(foldsOnDone({ status: "error" }), false);
  assert.equal(foldsOnDone({ status: "retry" }), false);
  assert.equal(foldsOnDone({ verdict: "SUPPORTED" }, { truncated: true }), false);
});

test("the length-limit warning is recognised", () => {
  assert.equal(parseLine("Stopped at the length limit; the last sentence may be cut").kind, "truncated");
});
