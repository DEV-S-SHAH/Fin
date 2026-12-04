// GENERATED from ui/src/studio/followups.ts - edit the .ts, then run `npm run build` in ui/.
const MAX_FOLLOWUPS = 4;
function followupList(res) {
  if (!res || res.status === "error" || !Array.isArray(res.followups)) return [];
  const asked = String(res.question || "").trim().toLowerCase();
  const seen = /* @__PURE__ */ new Set();
  const out = [];
  for (const item of res.followups) {
    if (typeof item !== "string") continue;
    const q = item.trim();
    const key = q.toLowerCase();
    if (!q || key === asked || seen.has(key)) continue;
    seen.add(key);
    out.push(q);
    if (out.length >= MAX_FOLLOWUPS) break;
  }
  return out;
}
export {
  MAX_FOLLOWUPS,
  followupList
};
