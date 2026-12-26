// GET /api/session, and the names of saved custom tasks that come with it. No imports: the details page must work without mascot.js.
export const NO_ANSWER = "robocoder serve did not answer. Check that it is still running, then try again.";

// The session, or null when there is no API (404: a static server). Every other failure throws NO_ANSWER.
export async function sessionInfo() {
  let j = null;
  try {
    const res = await fetch("/api/session", { signal: AbortSignal.timeout(10000) }); // a stalled server counts as no answer
    if (res.status === 404) return null;
    if (res.ok) j = await res.json();
  } catch { /* thrown below */ }
  if (typeof j?.csrf !== "string") throw new Error(NO_ANSWER);
  taskNames = j.task_names ?? {};
  return j;
}

// ---- names of saved custom tasks, for display only: links, requests and saved runs keep the id
const CUSTOM_ID = /^custom_[0-9a-f]{12}$/; // NAME_RE in robocoder/customtasks.py
let taskNames = {}; // id -> name, from the newest session answer
// "name (id)", or the id alone: a built-in task, no name, or a deleted task.
export const taskLabel = (id) => (CUSTOM_ID.test(id) && typeof taskNames[id] === "string" ? `${taskNames[id]} (${id})` : id);
// Reads the names again if a custom task is about to be shown. After a second the page shows without them.
// res: the answer that brought the ids. A static server is not asked: Chrome would log the 404 as an error.
export async function loadTaskNames(ids, res) {
  if (!ids.some((id) => CUSTOM_ID.test(id)) || (res && !/^robocoder\b/.test(res.headers.get("Server") ?? ""))) return;
  await Promise.race([sessionInfo().catch(() => null), new Promise((r) => setTimeout(r, 1000))]);
}
