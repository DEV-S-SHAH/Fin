// GENERATED from ui/src/studio/store.ts - edit the .ts, then run `npm run build` in ui/.
import { loadPref } from "./util.js";
const listeners = /* @__PURE__ */ new Set();
const state = {
  /* data */
  stats: null,
  companies: [],
  entities: [],
  graph: { nodes: [], links: [], seeds: [] },
  graphLoading: false,
  selected: null,
  /* graph view */
  cited: /* @__PURE__ */ new Set(),
  hiddenTypes: /* @__PURE__ */ new Set(),
  showLabels: loadPref("labels", true),
  legendOpen: loadPref("legend", false),
  hops: loadPref("hops", 2),
  graphLimit: loadPref("graphLimit", 150),
  /* query */
  question: "",
  answer: null,
  streaming: "",
  busy: false,
  phase: null,
  tab: "answer",
  /* model backend */
  rag: null,
  /* ui */
  view: loadPref("view", "ask"),
  lastQuestion: loadPref("lastQuestion", "")
};
function subscribe(fn) {
  listeners.add(fn);
  return () => listeners.delete(fn);
}
function set(patch) {
  let changed = false;
  const keys = [];
  for (const [key, value] of Object.entries(patch)) {
    if (state[key] === value) continue;
    state[key] = value;
    keys.push(key);
    changed = true;
  }
  if (changed) notify(keys);
  return changed;
}
function setCollection(key, next) {
  return set({ [key]: next instanceof Set ? next : new Set(next) });
}
function notify(keys) {
  for (const fn of listeners) {
    try {
      fn(state, keys);
    } catch (error) {
      console.error("state listener failed", error);
    }
  }
}
export {
  set,
  setCollection,
  state,
  subscribe
};
