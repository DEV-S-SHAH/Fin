// Run: node --test ui/fingraph/studio/followups.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { followupList } from "./followups.js";

test("suggestions come from the answer, trimmed, once each, at most four", () => {
  const res = { followups: [" What does Anthropic do? ", "what does anthropic do?", "", 7,
    "What are Anthropic's main risk factors?", "Who are Anthropic's competitors?",
    "How did Anthropic's revenue change?", "What is Anthropic's compute spend?"] };
  assert.deepEqual(followupList(res), [
    "What does Anthropic do?",
    "What are Anthropic's main risk factors?",
    "Who are Anthropic's competitors?",
    "How did Anthropic's revenue change?",
  ]);
});

test("a reply without suggestions shows none", () => {
  assert.deepEqual(followupList({}), []);
  assert.deepEqual(followupList({ followups: null }), []);
  assert.deepEqual(followupList({ status: "error", followups: ["What?"] }), []);
});

test("the question just asked is not suggested back", () => {
  assert.deepEqual(followupList({ question: "What does Costco do?",
    followups: ["What does Costco do?", "What are Costco's risks?"] }), ["What are Costco's risks?"]);
});
