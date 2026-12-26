// "Outside submissions" at the bottom of #/leaderboard: verdicts from verdicts/index.json next to the data file, and the
// form that publishes that file under `robocoder serve`.
// The format and the ranking rule are in docs/SUBMISSIONS.md. The JSON is untrusted: text nodes only, bad entries are left out.
import { el, statusLine } from "./ui.js";
import { NO_ANSWER, loadTaskNames, sessionInfo, taskLabel } from "./session.js";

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
    el("p", { class: "job-sub" }, el("span", { class: "submitted" }, "Submitted"), " ", [field(v.agent, "agent"), field(v.model, "model"), taskLabel(field(v.task, "task"))].join(", ")),
    !verified && el("ul", { class: "job-sub", "aria-label": "Reasons" }, ...v.reasons.map((r) => {
      const why = REASONS.get(r.code);
      return el("li", {}, why ? `${why}: ${clean(r.message)}` : clean(r.message));
    })));
}

// Returns { status, nodes } for the page. A missing index is normal: most checkouts publish none.
function load(res) {
  return read(res).catch(() => ({ status: "The submission verdicts could not be read.", nodes: [] }));
}
async function read(res) {
  const none = { status: "No submission verdicts are published here.", nodes: [] };
  if (!res) throw new Error("no answer");
  if (res.status === 404) return none;
  if (!res.ok) throw new Error(`${res.status}`);
  const index = await res.json();
  if (!isObject(index) || index.schema_version !== 1 || !Array.isArray(index.submissions)) throw new Error("format");
  const scope = index.scope_errors ?? [];
  const badScope = !Array.isArray(scope) || scope.length > 0;
  const good = index.submissions.filter(readable);
  await loadTaskNames(good.map((v) => v.task), res);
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

const MAX_BYTES = 16 * 1024 * 1024; // MAX_RESULT_BYTES in robocoder/submissions.py; the server checks again

async function publish(text, mode) {
  const sess = await sessionInfo(); // a fresh token, so a restarted server does not refuse a page that was open before
  if (!sess) throw new Error(NO_ANSWER);
  const res = await fetch("/api/submissions/verdicts", {
    method: "POST", headers: { "Content-Type": "application/json", "X-CSRF-Token": sess.csrf, "X-Publish-Mode": mode }, body: text,
  }).catch(() => { throw new Error(NO_ANSWER); });
  const reply = await res.json().catch(() => null);
  if (!res.ok || !Number.isInteger(reply?.published)) throw new Error(typeof reply?.error === "string" ? clean(reply.error) : `The server answered ${res.status}.`);
  return reply;
}

// What a publish did, as { text, detail } for the status line.
function outcome(reply, mode) {
  if (mode === "replace") return { text: `Replaced all published verdicts with ${reply.published} verdict${reply.published === 1 ? "" : "s"}.`, detail: "" };
  const [added, updated, unchanged, older, twice] = ["added", "updated", "unchanged", "older", "duplicates"].map((k) => (Array.isArray(reply[k]) ? reply[k].map((n) => clean(String(n))) : []));
  const counts = [`${added.length} added`, `${updated.length} updated`, unchanged.length && `${unchanged.length} unchanged`, older.length && `${older.length} not used`,
    twice.length && `${twice.length} with duplicates removed`];
  const names = (label, list) => list.length > 0 && `${label}: ${list.slice(0, 10).join(", ")}${list.length > 10 ? ` and ${list.length - 10} more` : ""}.`;
  return {
    text: `${added.length || updated.length || twice.length ? "Published" : "Nothing changed"}: ${counts.filter(Boolean).join(", ")}.`,
    detail: [names("Added", added), names("Updated", updated), names("Not used, because the published verdict is newer", older),
      names("Published more than once before, now once", twice)].filter(Boolean).join(" "),
  };
}

// Publishing writes results/verdicts/index.json, so it is offered only if this list is that file, on a server that allows it.
// A static server is not asked for a session: Chrome would log the 404 as an error.
async function canPublish(url, res) {
  if (url.origin !== location.origin || url.pathname !== "/results/verdicts/index.json" || !/^robocoder\b/.test(res?.headers.get("Server") ?? "")) return false;
  const sess = await sessionInfo().catch(() => null);
  return sess?.capabilities?.loopback === true;
}

function publishForm(refresh) {
  const file = el("input", { type: "file", id: "verdicts-file", accept: ".json,application/json" });
  const text = el("textarea", { id: "verdicts-text", rows: "4", spellcheck: "false", autocomplete: "off" });
  const replace = el("input", { type: "checkbox", id: "verdicts-replace" });
  const send = el("button", { type: "submit", class: "btn" }, "Publish verdicts");
  const result = statusLine({ id: "verdicts-status" });
  const fail = (why) => result.setStatus(`Not published: ${why}`, { kind: "error", detail: "" });
  file.addEventListener("click", () => { file.value = ""; }); // so that choosing a corrected file again is a change
  file.addEventListener("change", async () => {
    const f = file.files[0];
    if (!f) return;
    text.value = ""; // never leave another file's text next to this name
    result.clearStatus();
    if (f.size > MAX_BYTES) return fail("the file is larger than 16 MB.");
    try {
      const t = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(await f.arrayBuffer()); // f.text() would repair bad bytes
      if (file.files[0] === f) text.value = t;
    } catch { fail("the file could not be read as UTF-8 text."); }
  });
  const form = el("form", { id: "verdicts-publish", novalidate: true, "aria-labelledby": "verdicts-publish-title" },
    el("h3", { id: "verdicts-publish-title" }, "Publish new verdicts"),
    el("p", {}, "Use the index.json from the submission-verdicts artifact of the pull request check, or from your own verification. Its verdicts are added to the published verdicts. A submission that is already published is updated, unless its published verdict is newer."),
    el("div", { class: "wf-field" }, el("label", { for: "verdicts-file" }, "Verdicts file (index.json)"), file),
    el("div", { class: "wf-field" }, el("label", { for: "verdicts-text" }, "Verdicts JSON"), text),
    el("label", { class: "verdicts-replace" }, replace, "Replace all published verdicts"),
    send, result);
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (send.getAttribute("aria-disabled") === "true") return;
    const sent = text.value, mode = replace.checked ? "replace" : "merge";
    if (!sent.trim()) return fail("choose the file or paste its text first.");
    send.setAttribute("aria-disabled", "true"); // not `disabled`: that would drop keyboard focus
    result.setStatus("Publishing…", { kind: "running", detail: "" });
    try {
      const done = outcome(await publish(sent, mode), mode);
      if (text.value === sent) form.reset();
      await refresh();
      result.setStatus(done.text, { kind: "ok", detail: done.detail });
    } catch (ex) {
      fail(ex.message);
    } finally {
      send.removeAttribute("aria-disabled");
    }
  });
  return form;
}

export function mountSubmissions(box, dataUrl) {
  const url = new URL("verdicts/index.json", dataUrl);
  const status = el("p", { role: "status" });
  const list = el("div");
  const body = el("div", { id: "submissions-body" }, list);
  // Loaded on request: Chrome logs an error for every missing file, and most checkouts have no verdicts.
  const btn = el("button", { type: "button", class: "btn", "aria-expanded": "false", "aria-controls": "submissions-body" }, "Show verdicts");
  let opened = 0; // raised by every press, so an answer that comes after closing is dropped
  btn.addEventListener("click", async () => {
    const my = ++opened;
    const open = btn.getAttribute("aria-expanded") !== "true";
    btn.setAttribute("aria-expanded", String(open));
    btn.textContent = open ? "Hide verdicts" : "Show verdicts";
    list.replaceChildren();
    body.replaceChildren(list);
    status.textContent = open ? "Loading verdicts…" : "";
    if (!open) return;
    const show = async () => {
      const res = await fetch(url).catch(() => null);
      const view = await load(res);
      if (my !== opened) return null;
      status.textContent = view.status;
      list.replaceChildren(...view.nodes);
      return res;
    };
    const res = await show();
    if (res && await canPublish(url, res) && my === opened) body.append(publishForm(show));
  });
  box.append(el("section", { id: "submissions", "aria-labelledby": "submissions-title" },
    el("h2", { id: "submissions-title" }, "Outside submissions"),
    el("p", {}, "Runs sent in by other people as pull requests. Only submissions that are verified and ranking-eligible can rank. Verdicts from pull request checks are never ranking-eligible: a maintainer has to verify the run with the private held-out seeds first. This list does not change the ranking above."),
    el("p", {}, "Agent and model names are the submitter's own and are not checked. A submission is always marked as submitted and never counts toward an agent of our own runs, even if it uses the same name."),
    btn, status, body));
}
