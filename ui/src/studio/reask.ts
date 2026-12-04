/* When EDGAR misses the Tier-1 budget on a cold start, the server answers
 * `status: "retry"` and warms the filing into its cache in the background
 * (`background_task_scheduled: true`). Asking again is then served from disk,
 * so the studio does that once or twice itself instead of leaving the reader
 * to guess when to retry.
 *
 * Only that one state qualifies. An answer, a refusal or a GAP is final, and a
 * retry with nothing warming has no reason to succeed on a second try. The
 * re-ask goes through the same path as a typed question, so whatever comes
 * back is graded and tagged exactly as any other answer.
 */

/** The server's warm-up has a 30 s budget; the typical one lands in under 10. */
export const REASK_DELAYS_MS = [6000, 12000];
export const MAX_AUTO_REASKS = REASK_DELAYS_MS.length;

/** Milliseconds to wait before re-asking, or `null` when this result should not be re-asked. */
export function reaskDelay(result: any, attempt = 0): number | null {
  if (!result || typeof result !== "object") return null;
  if (result.status !== "retry" || result.background_task_scheduled !== true) return null;
  if (!Number.isInteger(attempt) || attempt < 0 || attempt >= MAX_AUTO_REASKS) return null;
  return REASK_DELAYS_MS[attempt];
}
