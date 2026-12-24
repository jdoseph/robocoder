// "Outside submissions" at the bottom of #/leaderboard: read-only verdicts from verdicts/index.json next to the data file.
// The format and the ranking rule are in docs/SUBMISSIONS.md. The JSON is untrusted: text nodes only, bad entries are left out.
import { el } from "./ui.js";

const REASONS = new Map([
  ["invalid_submission_name", "The folder name is not allowed"],
  ["missing_files", "Files are missing or not allowed"],
  ["invalid_result", "The result file is not valid"],
  ["unknown_task", "The task is not an official one"],
  ["task_version_mismatch", "The run does not match the current version of the task"],
  ["leak_flag", "The leak audit is missing or not clean"],
  ["bad_hash_chain", "The run record does not match its hash chain"],
  ["incomplete_provenance", "The record of how the run was made is incomplete"],
  ["replay_mismatch", "Running the controller again gave a different result"],
]);
const RESERVED = ["README.md", ".gitkeep", "verdicts.json", "index.json"];

const isObject = (x) => x !== null && typeof x === "object" && !Array.isArray(x);
// Control and invisible formatting characters (such as text-direction overrides) become spaces; very long text is cut.
const clean = (s) => {
  const t = s.replace(/[\p{Cc}\p{Cf}\s]+/gu, " ").trim();
  return t.length > 500 ? `${t.slice(0, 499)}…` : t;
};
const field = (x, name) => (typeof x === "string" && clean(x)) || `${name} not recorded`;

// The same checks as SubmissionVerdict.from_dict in robocoder/submissions.py.
function readable(v) {
  if (!isObject(v) || v.schema_version !== 1 || typeof v.submission !== "string" || !clean(v.submission)) return false;
  const { reasons = [], notes = [], seeds_replayed = 0, verified_at = "", heldout_verified = false, ranking_eligible = false } = v; // absent is fine, null is not
  if (!Array.isArray(notes) || !notes.every((n) => typeof n === "string") || !Number.isInteger(seeds_replayed) || seeds_replayed < 0) return false;
  if (typeof verified_at !== "string" || typeof heldout_verified !== "boolean" || typeof ranking_eligible !== "boolean") return false;
  if (!["run_id", "agent", "model", "task", "task_hash", "heldout_mode"].every((k) => v[k] == null || typeof v[k] === "string")) return false;
  if (!(v.solved == null || typeof v.solved === "boolean") || !(v.task_version == null || Number.isInteger(v.task_version)) || !(v.score == null || Number.isFinite(v.score))) return false;
  if (!Array.isArray(reasons) || !reasons.every((r) => isObject(r) && typeof r.code === "string" && typeof r.message === "string")) return false;
  return v.status === "VERIFIED" ? !reasons.length : v.status === "REJECTED" && reasons.length > 0;
}
// The same rule as can_rank in robocoder/submissions.py. This only labels a row; the ranking never reads it.
const canRank = (v) => v.status === "VERIFIED" && v.ranking_eligible === true && v.heldout_verified === true && v.heldout_mode === "salted"
  && /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/.test(v.submission) && !RESERVED.includes(v.submission);

function row(v, blocked) {
  const verified = v.status === "VERIFIED";
  const label = !verified ? "Rejected" : canRank(v) && !blocked ? "Verified, ranking-eligible" : "Verified, not ranking-eligible";
  return el("li", {},
    el("h3", { class: "job-task" }, clean(v.submission)),
    el("span", { class: "job-status", "data-look": verified ? "ok" : "error" }, label),
    el("p", { class: "job-sub" }, [field(v.agent, "agent"), field(v.model, "model"), field(v.task, "task")].join(", ")),
    !verified && el("ul", { class: "job-sub", "aria-label": "Reasons" }, ...v.reasons.map((r) => {
      const why = REASONS.get(r.code);
      return el("li", {}, why ? `${why}: ${clean(r.message)}` : clean(r.message));
    })));
}

// Returns { status, nodes } for the page. A missing index is normal: most checkouts publish none.
async function load(url) {
  const none = { status: "No submission verdicts are published here.", nodes: [] };
  const res = await fetch(url);
  if (res.status === 404) return none;
  if (!res.ok) throw new Error(`${res.status}`);
  const index = await res.json();
  if (!isObject(index) || index.schema_version !== 1 || !Array.isArray(index.submissions)) throw new Error("format");
  const scope = index.scope_errors ?? [];
  const badScope = !Array.isArray(scope) || scope.length > 0;
  const good = index.submissions.filter(readable);
  const left = index.submissions.length - good.length;
  const blocked = badScope || left > 0; // load_verdicts_index refuses the whole index in both cases
  if (!index.submissions.length && !blocked) return none;
  const ok = good.filter((v) => v.status === "VERIFIED").length;
  const nodes = [];
  if (badScope) {
    const errors = Array.isArray(scope) ? scope.filter((e) => typeof e === "string") : [];
    nodes.push(el("div", { id: "submissions-scope" },
      el("p", {}, "This index comes from a check that found changes a submission may not make, so nothing in it can rank."),
      errors.length > 0 && el("ul", { class: "job-sub" }, ...errors.map((e) => el("li", {}, clean(e))))));
  }
  if (good.length) nodes.push(el("ul", { id: "submissions-list" }, ...good.map((v) => row(v, blocked))));
  return {
    status: `${good.length} submission${good.length === 1 ? "" : "s"}: ${ok} verified, ${good.length - ok} rejected.${left ? ` ${left} ${left === 1 ? "entry" : "entries"} could not be read and ${left === 1 ? "is" : "are"} left out, so nothing in this index can rank.` : ""}`,
    nodes,
  };
}

export function mountSubmissions(box, dataUrl) {
  const status = el("p", { role: "status" });
  const body = el("div", { id: "submissions-body" });
  // Loaded on request: Chrome logs an error for every missing file, and most checkouts have no verdicts.
  const btn = el("button", { type: "button", class: "btn", "aria-expanded": "false", "aria-controls": "submissions-body" }, "Show verdicts");
  let opened = 0; // raised by every press, so an answer that comes after closing is dropped
  btn.addEventListener("click", async () => {
    const my = ++opened;
    const open = btn.getAttribute("aria-expanded") !== "true";
    btn.setAttribute("aria-expanded", String(open));
    btn.textContent = open ? "Hide verdicts" : "Show verdicts";
    body.replaceChildren();
    status.textContent = open ? "Loading verdicts…" : "";
    if (!open) return;
    const view = await load(new URL("verdicts/index.json", dataUrl)).catch(() => ({ status: "The submission verdicts could not be read.", nodes: [] }));
    if (my !== opened) return;
    status.textContent = view.status;
    body.replaceChildren(...view.nodes);
  });
  box.append(el("section", { id: "submissions", "aria-labelledby": "submissions-title" },
    el("h2", { id: "submissions-title" }, "Outside submissions"),
    el("p", {}, "Runs sent in by other people as pull requests. Only submissions that are verified and ranking-eligible can rank. Verdicts from pull request checks are never ranking-eligible: a maintainer has to verify the run with the private held-out seeds first. This list does not change the ranking above."),
    btn, status, body));
}
