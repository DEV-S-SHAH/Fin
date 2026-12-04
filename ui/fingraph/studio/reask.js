// GENERATED from ui/src/studio/reask.ts - edit the .ts, then run `npm run build` in ui/.
const REASK_DELAYS_MS = [6e3, 12e3];
const MAX_AUTO_REASKS = REASK_DELAYS_MS.length;
function reaskDelay(result, attempt = 0) {
  if (!result || typeof result !== "object") return null;
  if (result.status !== "retry" || result.background_task_scheduled !== true) return null;
  if (!Number.isInteger(attempt) || attempt < 0 || attempt >= MAX_AUTO_REASKS) return null;
  return REASK_DELAYS_MS[attempt];
}
export {
  MAX_AUTO_REASKS,
  REASK_DELAYS_MS,
  reaskDelay
};
