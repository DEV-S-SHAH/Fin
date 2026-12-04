// Run: node --test ui/fingraph/studio/history.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { searchChats } from "./history.js";

const chats = [
  { id: "a", title: "Apple net sales FY2026", updatedAt: 3,
    turns: [{ question: "What was Apple's total net sales in fiscal 2026?", result: { text: "Net sales were $416.2 billion." } }] },
  { id: "b", title: "Microsoft cloud revenue", updatedAt: 2,
    turns: [{ question: "How fast did Azure grow?", result: { text: "Intelligent Cloud revenue rose; Apple is not discussed." } }] },
  { id: "c", title: "Tesla deliveries", updatedAt: 1, turns: [{ question: "Deliveries in Q3?", result: { error: "model failed" } }] },
];

test("an empty query finds nothing", () => {
  assert.deepEqual(searchChats(chats, "  "), []);
});

test("title matches rank before matches inside the conversation", () => {
  const hits = searchChats(chats, "apple");
  assert.deepEqual(hits.map((h) => h.chat.id), ["a", "b"]);
  assert.equal(hits[0].field, "title");
  assert.equal(hits[1].field, "answer");
});

test("a hit carries the snippet split around the match, case kept", () => {
  const [hit] = searchChats(chats, "azure");
  assert.equal(hit.chat.id, "b");
  assert.equal(hit.field, "question");
  assert.equal(hit.snippet.match, "Azure");
  assert.equal(`${hit.snippet.before}${hit.snippet.match}${hit.snippet.after}`, "How fast did Azure grow?");
});

test("long text is trimmed around the match with ellipses", () => {
  const long = { id: "d", title: "x", updatedAt: 0,
    turns: [{ question: "q", result: { text: `${"a ".repeat(100)}needle${" b".repeat(100)}` } }] };
  const [hit] = searchChats([long], "needle");
  assert.ok(hit.snippet.before.startsWith("…"));
  assert.ok(hit.snippet.after.endsWith("…"));
  assert.ok(hit.snippet.before.length < 50 && hit.snippet.after.length < 80);
});

test("every word must appear somewhere in the chat", () => {
  assert.deepEqual(searchChats(chats, "apple sales").map((h) => h.chat.id), ["a"]);
  assert.deepEqual(searchChats(chats, "apple tesla"), []);
});

test("archived chats stay searchable", () => {
  const hits = searchChats([{ id: "a", title: "Apple capex", archived: true, updatedAt: 1, turns: [] }], "capex");
  assert.equal(hits.length, 1);
});
