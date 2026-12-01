/* Suggested follow-up questions under an answer.
 *
 * The server writes them (with the configured model, or a deterministic set);
 * this only decides which to show. Each is asked with a click as a fresh
 * question, so the server already made sure a company suggestion names the
 * company. Kept free of the DOM so it can be tested in Node.
 */

export const MAX_FOLLOWUPS = 4;

/** The suggestions to show for `res`: trimmed strings, once each, at most four. */
export function followupList(res) {
  if (!res || res.status === "error" || !Array.isArray(res.followups)) return [];
  const asked = String(res.question || "").trim().toLowerCase();
  const seen = new Set();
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
