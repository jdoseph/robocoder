// Jobs list page (#/jobs, docs/WEB_FIRST.md W5a). Opening a job (#/job/<id>) is W5b.
import { tasksName, withSession } from "../workbench.js";
import { loadTaskNames } from "./session.js";
import { el } from "./ui.js";

const isDone = (job) => job.status !== "queued" && job.status !== "running";
const readable = (job) => job && typeof job === "object" && /^[0-9a-f]{48}$/.test(job.run_id) && typeof job.status === "string";

async function getList() {
  const res = await fetch("/api/runs");
  if (!res.ok) throw Object.assign(new Error("job list"), { status: res.status });
  return (await res.json()).runs.filter(readable);
}

// The server lists a finished job past its 1 h TTL until the next GET /api/runs/<id> or new run, and the list has no finish time.
// So when a job is done, ask for one job (any id drops every expired one) and read the list again.
// A job that still waits or runs cannot have expired, so asking for it never logs a 404.
async function loadJobs() {
  const jobs = await getList();
  if (!jobs.some(isDone)) return jobs;
  await fetch(`/api/runs/${(jobs.find((j) => !isDone(j)) ?? jobs[0]).run_id}`);
  return getList();
}

// "3 of 4 solved" when only some trials were solved, else "". Only runs of several tasks or trials have `results`, one row per trial.
function partText({ status, summary }) {
  const rows = summary?.results;
  if (status !== "finished" || summary?.solved === true || !Array.isArray(rows) || !rows.every((r) => typeof r?.solved === "boolean")) return "";
  const solved = rows.filter((r) => r.solved).length;
  return solved > 0 && solved < rows.length ? `${solved} of ${rows.length} solved` : "";
}
function statusText(job) {
  const { status, position, summary, error } = job;
  if (status === "queued") return Number.isInteger(position) ? `Queued, position ${position}` : "Queued";
  if (status === "running") return "Running";
  if (status === "finished") return summary ? `Finished, ${summary.solved === true ? "solved" : partText(job) || "not solved"}` : "Finished";
  if (status === "cancelled") return "Cancelled";
  if (status === "error") return error ? `Error: ${error}` : "Error";
  return status;
}
const look = (job) => (partText(job) ? "part" : lookOf(job)); // "part": neither the pass nor the fail color
const lookOf = ({ status, summary }) => (status === "finished" && summary?.solved === true ? "ok" : status === "finished" || status === "error" ? "error" : status);
const count = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

const tasksOf = (job) => (Array.isArray(job.tasks) && job.tasks.length ? job.tasks.map(String) : [String(job.task)]);

function row(job) {
  const used = job.summary?.attempts_used;
  const tasks = tasksOf(job);
  const trials = Number.isInteger(job.trials) && job.trials > 0 ? job.trials : 1;
  const runs = tasks.length * trials, max = runs * job.max_attempts; // max_attempts is per trial, attempts_used is over all of them
  const size = runs === 1 ? "" : `${count(tasks.length, "task")}, ${count(trials, "trial")}${tasks.length > 1 ? " each" : ""}, `;
  const attempts = size + (isDone(job) && Number.isInteger(used) ? `${used} of ${count(max, "attempt")}` : `up to ${count(max, "attempt")}`);
  return el("li", {}, el("a", { href: `#/job/${job.run_id}` },
    el("span", { class: "job-task" }, tasksName(tasks)), " ",
    el("span", { class: "job-status", "data-look": look(job) }, statusText(job)), " ",
    el("span", { class: "job-sub" }, `${job.provider}, ${job.model}, ${attempts}`)));
}

const text = (...kids) => el("p", { class: "wf-placeholder-body" }, ...kids);

export function render(ctx) {
  const status = el("p", { class: "muted", role: "status" }, "Loading jobs…");
  const body = el("div", { class: "jobs-body" });
  const newRun = el("a", { class: "btn primary", href: "#/new" }, "New run");
  const refresh = el("button", { type: "button", class: "btn", hidden: "" }, "Refresh");
  const actions = el("div", { class: "wf-actions" }, newRun, refresh);
  const section = el("section", { class: "card solo wf-placeholder", "data-route": "jobs" },
    ctx.figure("neutral", "idle", 120), el("h1", {}, "Jobs"), status, body, actions);
  ctx.app.replaceChildren(section);

  // Only `body` moves, so the heading or Refresh keeps focus. Jobs come after the buttons, a message before them.
  const show = (statusLine, jobs, ...message) => {
    status.textContent = statusLine;
    section.classList.toggle("solo", !jobs);
    section.classList.toggle("wf-placeholder", !jobs);
    section.classList.toggle("jobs", Boolean(jobs));
    body.replaceChildren(...(jobs ? [el("ul", { id: "jobs-list" }, ...jobs.map(row))] : message));
    if (jobs) actions.after(body); else actions.before(body);
  };

  let busy = false;
  const load = async () => {
    if (busy) return;
    busy = true;
    status.textContent = "Loading jobs…";
    try {
      const jobs = await loadJobs();
      await loadTaskNames(jobs.flatMap(tasksOf));
      const at = new Date().toLocaleTimeString();
      if (jobs.length) show(`${jobs.length} ${jobs.length === 1 ? "job" : "jobs"}, newest first. Updated ${at}.`, jobs);
      else show(`No jobs. Updated ${at}.`, null, text("This page will list queued, running and finished jobs once you start a run. Until then, there is nothing to follow here."));
    } catch (e) {
      if (e.status === 403) show("The job list is off.", null, text("This server was started with ", el("code", {}, "--allow-non-loopback"), ", so it does not list jobs. Start it without that option to see them."));
      else show("The job list could not be loaded.", null, text("Check that ", el("code", {}, "robocoder serve"), " is still running, then press Refresh."));
    }
    busy = false;
  };
  refresh.addEventListener("click", load);

  withSession(ctx, (sess) => {
    if (sess) {
      refresh.hidden = false;
      load();
      return;
    }
    newRun.href = "#/"; // the same link, so it keeps focus
    newRun.textContent = "View saved runs";
    refresh.remove();
    show("", null, text("This page will list jobs when it is opened from a running server. Until then, it is read-only."),
      el("p", { class: "notice wf-serve-note" }, "Interactive actions on this page require ", el("code", {}, "robocoder serve"), "."));
  }, (box) => show("", null, box));
}
