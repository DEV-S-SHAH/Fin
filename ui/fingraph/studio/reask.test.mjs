import test from "node:test";
import assert from "node:assert/strict";
import { reaskDelay, MAX_AUTO_REASKS } from "./reask.js";

const warming = { status: "retry", background_task_scheduled: true };

test("a retry whose filing is being warmed is re-asked, first sooner than second", () => {
  const first = reaskDelay(warming, 0);
  const second = reaskDelay(warming, 1);
  assert.ok(first > 0 && second > first);
});

test("gives up after the cap, so a dead EDGAR cannot loop forever", () => {
  assert.equal(reaskDelay(warming, MAX_AUTO_REASKS), null);
  assert.equal(reaskDelay(warming, MAX_AUTO_REASKS + 5), null);
});

test("a retry with nothing warming is left to the reader", () => {
  assert.equal(reaskDelay({ status: "retry", background_task_scheduled: false }, 0), null);
  assert.equal(reaskDelay({ status: "retry" }, 0), null);
});

test("answers, refusals and gaps are never re-asked", () => {
  for (const status of ["ok", "error", "not_found", "multi_company", undefined]) {
    assert.equal(reaskDelay({ status, background_task_scheduled: true }, 0), null);
  }
});

test("tolerates a missing or malformed result", () => {
  assert.equal(reaskDelay(null, 0), null);
  assert.equal(reaskDelay(undefined, 0), null);
  assert.equal(reaskDelay("retry", 0), null);
});
