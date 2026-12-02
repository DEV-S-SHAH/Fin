// Run: node --test ui/fingraph/studio/samples.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { pickSampleQuestions } from "./samples.js";

const GRAPH = [
  { name: "Apple Inc.", latest: { fiscal_year: 2026 } },
  { name: "MICROSOFT CORP", latest: { fiscal_year: 2026 } },
  { name: "Tesla, Inc.", latest: { fiscal_year: 2025 } },
];
const seeded = (seed) => () => (seed = (seed * 1664525 + 1013904223) % 4294967296) / 4294967296;

test("a fresh chat offers four different questions, never repeated", () => {
  for (let i = 1; i <= 40; i++) {
    const qs = pickSampleQuestions(GRAPH, seeded(i));
    assert.equal(qs.length, 4);
    assert.equal(new Set(qs).size, 4);
  }
});

test("the questions are not all about one company", () => {
  for (let i = 1; i <= 40; i++) {
    const qs = pickSampleQuestions(GRAPH, seeded(i));
    const apple = qs.filter((q) => /apple/i.test(q)).length;
    assert.ok(apple <= 2, `too many Apple questions: ${qs.join(" | ")}`);
  }
});

test("each new chat can show something different", () => {
  const seen = new Set();
  for (let i = 1; i <= 40; i++) seen.add(pickSampleQuestions(GRAPH, seeded(i)).join("|"));
  assert.ok(seen.size > 10);
});

test("companies outside the graph and general finance concepts are suggested too", () => {
  const all = new Set();
  for (let i = 1; i <= 80; i++) pickSampleQuestions(GRAPH, seeded(i)).forEach((q) => all.add(q));
  const text = [...all].join("\n");
  assert.match(text, /Nvidia|Amazon|Alphabet|Meta|Rivian/);
  assert.match(text, /What is (free cash flow|EBITDA|operating margin)|How is/i);
});

test("an empty graph still gives four varied questions", () => {
  const qs = pickSampleQuestions([], seeded(7));
  assert.equal(qs.length, 4);
  assert.equal(new Set(qs).size, 4);
});

test("a covered company's questions name its own latest fiscal year", () => {
  const all = new Set();
  for (let i = 1; i <= 80; i++) pickSampleQuestions(GRAPH, seeded(i)).forEach((q) => all.add(q));
  assert.ok([...all].some((q) => /Tesla/.test(q) && /fiscal 2025/.test(q)));
});
