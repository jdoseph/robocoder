// robocoder Workbench (version B): shared shell routes, Run screen, Leaderboard screen, new-run form.
// Spec: docs/design/workbench-B.md. Safety: no inline script/style, every string goes in as a text node (el()), same-origin URLs only.
// Routes live in web/pages/routes.js.
import { parseHash, renderNotFound, renderPlaceholder } from "./pages/routes.js";
import { foreman, runState, setState as setForeman } from "./mascot.js";
import { mount as mountForeman3d } from "./foreman3d.js";
import { show as showScene, taskScene } from "./scenes3d.js";
import { NO_ANSWER, sessionInfo, taskLabel } from "./pages/session.js";
import { openModelOutput } from "./pages/model-output.js";

export { NO_ANSWER, sessionInfo };
const ADAPTERS = { claude: "Claude Code", agy: "Antigravity CLI", grok: "Grok Build", generic: "Generic command", http_llm: "HTTP LLM", scripted: "Scripted baseline" };
const FEEDBACK_RE = /^feedback\/[0-9A-Za-z_.-]+\.md$/;
const dur2 = (x) => {
  if (x == null || !Number.isFinite(x)) return null;
  const s = Math.round(x);
  return s >= 60 ? `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, "0")}s` : `${s}s`;
};

// The class of a text that is on one line and cut off, unless it has a name: the id after it must stay readable.
const labelClass = (base, text) => (/ \(custom_[0-9a-f]{12}\)/.test(text) ? `${base} named` : base);

// ---- live runs (POST /api/runs under `robocoder serve`); module state survives re-renders. The API key is never stored here.
// runs: every run this tab started, oldest first, each with its own event stream, cancel token and Stop state.
// alias: the run `#/run/live` shows, fixed while that page is open so a newer run cannot take its place.
const live = { runs: [], alias: null, timer: null, listeners: new Set() };
const isActive = (r) => r.status === "queued" || r.status === "running";
const notify = () => [...live.listeners].forEach((f) => f());

// The browser gives no click to a link that was replaced between press and release, so a redraw waits for the release (#149).
let press = null; // {over: a promise, release} while the pointer is down on a link or button
addEventListener("pointerdown", (e) => {
  if (press || !e.target.closest?.("a, button")) return;
  let release;
  const over = new Promise((ok) => { release = ok; });
  press = { over, release };
}, true);
const letGo = () => setTimeout(() => { press?.release(); press = null; }); // the click comes right after pointerup
for (const type of ["pointerup", "pointercancel"]) addEventListener(type, letGo, true);
for (const type of ["contextmenu", "blur"]) addEventListener(type, letGo); // after these the release may never be told

function liveEnd(r) {
  if (r.es) { r.es.close(); r.es = null; }
}
const endStatus = (solved, reason) => (solved ? "solved" : reason === "cancelled" ? "cancelled" : reason && reason !== "max_attempts" ? "error" : "out");

// A run of several tasks or trials does one task after the other, each `trials` times. A job is one trial of one task, numbered from 0 in that order.
const isMany = (r) => r.tasks.length * r.trials > 1;
const jobOf = (r, d) => {
  const task = r.tasks.indexOf(d.task);
  return task >= 0 && Number.isInteger(d.trial) && d.trial >= 0 && d.trial < r.trials ? task * r.trials + d.trial : Math.max(0, r.job);
};
const jobTask = (r, job) => r.tasks[Math.floor(job / r.trials)];
const jobName = (r, job) => [r.tasks.length > 1 && taskLabel(jobTask(r, job)), r.trials > 1 && `trial ${(job % r.trials) + 1} of ${r.trials}`].filter(Boolean).join(", ");
// The trials and tasks in a server reply or event, or what is known already.
const shape = (d, r) => ({
  tasks: Array.isArray(d.tasks) && d.tasks.length ? d.tasks.map(String) : r.tasks,
  trials: Number.isInteger(d.trials) && d.trials > 0 ? d.trials : r.trials,
});
export const tasksName = (tasks) => (tasks.length > 1 ? `${taskLabel(tasks[0])} and ${tasks.length - 1} more ${tasks.length === 2 ? "task" : "tasks"}` : taskLabel(tasks[0]));

// Why an agent call failed, as the harness words it (robocoder/explain.py). Rows from before that field, or a malformed one: null.
const causeOf = (e) => (["headline", "fix", "short", "detail"].every((k) => typeof e?.cause?.[k] === "string") ? e.cause : null);
const early = (cause) => (cause ? `stopped early: ${cause.short}` : "stopped early");
let errorOpen = null; // the attempt whose error details are open: a live run draws its page again on every event
// source: as in openModelOutput, or null. Two buttons can open it: one under the result, one in the details of a failure.
function outputButton(el, source, id, text) {
  if (!source) return null;
  const b = el("button", { type: "button", class: "btn btn-output", id }, text);
  b.addEventListener("click", () => openModelOutput(source, b, `#${id}`));
  return b;
}
function errorText(el, key, { headline, fix, detail }, source) {
  const details = el("details", {}, el("summary", {}, "Details"), el("pre", {}, detail), outputButton(el, source, "btn-output-details", "Show the model output") ?? "");
  details.open = errorOpen === key;
  details.addEventListener("toggle", () => { if (details.isConnected) errorOpen = details.open ? key : errorOpen === key ? null : errorOpen; });
  return [el("strong", {}, headline), el("p", { class: "fix" }, fix), details];
}

function onLiveEvent(r, type, d) {
  if (isMany(r) && Object.hasOwn(d, "trial")) r.job = jobOf(r, d); // on every event of a trial, so also when the first ones are lost
  const cur = () => r.attempts[r.attempts.length - 1];
  if (type === "queued") { if (r.status === "queued" && Number.isInteger(d.position)) r.position = d.position; } // replayed after a reload: a running run stays running
  else if (type === "run_started") Object.assign(r, { status: r.status === "queued" ? "running" : r.status, task: d.task ?? r.task, agent: d.agent ?? r.agent, model: d.model ?? r.model, max: d.max_attempts ?? r.max, ...shape(d, r) });
  else if (type === "trial_started") r.phase = "writing";
  else if (type === "trial_finished") { r.ends[r.job] = { status: endStatus(d.solved, d.stopped_reason), used: d.attempts_used ?? 0 }; r.phase = "between"; }
  else if (type === "attempt_started") { r.attempts.push({ job: r.job, attempt: d.attempt ?? r.attempts.length + 1, state: "run", passed: null }); r.phase = "writing"; }
  else if (type === "agent_done") r.phase = "evaluating";
  else if (type === "eval_done" && cur()) cur().seeds = Array.isArray(d.seeds) ? d.seeds.filter((s) => s && typeof s === "object").map((s) => ({ seed: s.seed, passed: s.passed === true, failure_reason: s.failure_reason ?? null, message: String(s.message ?? "") })) : null;
  else if (type === "attempt_finished" && cur()) {
    Object.assign(cur(), { state: d.passed ? "pass" : "fail", passed: Boolean(d.passed), score: d.score, error: d.error ?? null, cause: causeOf(d), message: String(d.message ?? ""),
      clip: Number.isInteger(d.clip) ? `/api/runs/${r.id}/clips/${d.clip}` : null, clip_seed: d.clip_seed, clip_seed_passed: d.clip_seed_passed, clip_gif: d.clip_gif === true, no_clip: d.no_clip,
      output: Number.isInteger(d.output) ? `/api/runs/${r.id}/outputs/${d.output}` : null });
    r.phase = "between";
  } else if (type === "cancelled") r.status = "cancelled";
  else if (type === "run_finished") {
    r.status = endStatus(d.solved, r.status === "cancelled" ? "cancelled" : d.stopped_reason);
    r.stopped_reason = d.stopped_reason ?? null;
    r.attempts_used = d.attempts_used ?? r.attempts.length;
    r.stopping = false;
    liveEnd(r);
  }
  notify();
}

// form is the request body. The CLI agents use the host's login: no key, no X-Api-Key header. Errors are texts for the page, with the status.
export async function startLive(csrf, form, key) {
  let res, j = null;
  try {
    res = await fetch("/api/runs", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf, ...(key ? { "X-Api-Key": key } : {}) },
      body: JSON.stringify(form),
    });
  } catch { throw new Error(NO_ANSWER); }
  try { j = await res.json(); } catch { /* fixed text below */ }
  if (!res.ok || !j || !j.run_id) {
    throw Object.assign(new Error(res.status === 429 ? "The run queue is full. Wait for a run to finish or stop one, then try again."
      : `The server refused the run (${j && typeof j.error === "string" ? j.error : res.status}). Check the task, ${form.agent ? "agent" : "provider"} and model, then try again.`), { status: res.status });
  }
  // the reply does not say whether the run started or waits: "queued" without a position reads "starting" until the first event
  const r = newRun({ id: j.run_id, status: "queued", position: null, task: form.task_id ?? form.tasks[0], tasks: form.tasks, trials: form.trials, agent: form.agent ?? form.provider, model: form.model ?? "default", max: form.max_attempts }, csrf, j.cancel_token);
  live.runs.push(r);
  saveTokens([...savedRuns(), { id: r.id, token: r.cancelToken }]);
  follow(r);
  notify();
}

// The keyless demo (#/start): the do-nothing baseline. No X-Api-Key header is sent. The session is read again on every start,
// because a restarted server has a new CSRF token. Errors are texts for the page.
export async function startDemo(taskId) {
  const sess = await sessionInfo();
  if (!sess) throw new Error(NO_ANSWER);
  let res, j = null;
  try {
    res = await fetch("/api/runs", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": sess.csrf },
      body: JSON.stringify({ agent: "scripted", task_id: taskId }),
    });
  } catch { throw new Error(NO_ANSWER); }
  try { j = await res.json(); } catch { /* fixed text below */ }
  if (!res.ok || !j || !j.run_id) {
    throw new Error(res.status === 429 ? "The run queue is full. Wait for a run to finish or stop one, then try again."
      : res.status === 403 ? "The demo is off on this server, because it was started with --allow-non-loopback. Start it without that option to try the demo."
      : `The server refused the demo (${j && typeof j.error === "string" ? j.error : res.status}).`);
  }
  const r = newRun({ id: j.run_id, status: "queued", position: null, task: taskId, agent: "scripted", model: "default", max: 1 }, sess.csrf, j.cancel_token);
  live.runs.push(r);
  saveTokens([...savedRuns(), { id: r.id, token: r.cancelToken }]);
  follow(r);
  notify();
}
// What happens next, once a demo has ended.
const demoNext = (el, task) => el("p", { id: "demo-next" }, "This was the demo. It runs the baseline, which does nothing, and it is not added to the leaderboard. Next, ",
  el("a", { href: `#/new?${new URLSearchParams({ task })}` }, "start a run with your own model"), ".");

// job: the trial that the last event was about (-1: none yet); ends: how each finished trial ended.
const newRun = (meta, csrf, cancelToken) => ({ ...meta, ...shape(meta, { tasks: [meta.task], trials: 1 }), job: -1, ends: {}, attempts: [], phase: "writing", csrf, cancelToken, stopping: false, es: null });

// Open a run's event stream (the event buffer replays from the first event). A browser allows about 6 connections per host and
// each stream holds one, so waiting runs that are not on screen are polled instead: a full queue would leave none for Stop.
function follow(r) {
  for (const o of live.runs) if (o !== r && o.status === "queued") liveEnd(o); // no attempts yet: a later replay repeats nothing
  if (!r.es) {
    const es = r.es = new EventSource(`/api/runs/${r.id}/events`);
    for (const t of ["queued", "run_started", "trial_started", "attempt_started", "agent_done", "eval_done", "attempt_finished", "trial_finished", "cancelled", "run_finished"]) {
      es.addEventListener(t, (ev) => { if (r.es !== es) return; try { onLiveEvent(r, t, JSON.parse(ev.data)); } catch { /* malformed event: ignored */ } });
    }
    es.onerror = () => { if (r.es === es && isActive(r) && es.readyState === 2) { r.phase = "lost"; notify(); } };
  }
  pollWaiting();
}

const waiting = () => live.runs.filter((r) => r.status === "queued" && !r.es && r.phase !== "lost");
function pollWaiting() {
  if (live.timer || !waiting().length) return;
  live.timer = setTimeout(async () => {
    await Promise.all(waiting().map(async (r) => {
      const { snap, gone } = await snapshot(r.id);
      if (gone && !r.es) r.phase = "lost"; // the server restarted: it will never start
      if (!snap || r.es) return; // no answer: the next poll asks again
      if (snap.status !== "queued") follow(r);
      else if (Number.isInteger(snap.position)) r.position = snap.position;
    }));
    live.timer = null;
    notify();
    pollWaiting();
  }, 1500);
}
async function snapshot(id) {
  try {
    const res = await fetch(`/api/runs/${id}`);
    return { gone: res.status === 404, snap: res.ok ? await res.json() : null };
  } catch { return { gone: false, snap: null }; }
}

// Calls show(session or null) once the session is read. If the server did not answer, fail(box) puts a message with a Retry button
// on the page; Retry asks again. When it works, focus goes to the heading, unless the user moved it to something that is still there.
// An error in show() itself is not about the session: it is shown as such, without Retry.
export async function withSession(ctx, show, fail) {
  const { el, app } = ctx;
  const ask = () => sessionInfo().then((sess) => ({ sess }), () => null);
  const build = async (sess) => {
    try { await show(sess); } catch (e) {
      if (ctx.isStale?.()) return;
      const had = app.contains(document.activeElement) && document.activeElement;
      // a heading can match :focus-visible without the keyboard (see app.js), so for a heading only the class counts
      const ring = had && had.matches(".kbd-focus, :focus-visible:not(h1)");
      const h1 = el("h1", { tabindex: "-1", class: ring ? "kbd-focus" : "" }, "This page could not be shown");
      app.replaceChildren(el("section", { class: "card solo wf-placeholder", id: "render-error" }, ctx.figure("confused", "fail", 120), h1,
        el("p", { class: "error", role: "alert" }, `Could not render: ${e.message}`), el("div", { class: "wf-actions" }, el("a", { class: "btn primary", href: "#/" }, "View saved runs"))));
      if (had) h1.focus();
    }
  };
  const first = await ask();
  if (ctx.isStale?.()) return; // the user already moved on while the request was in flight
  if (first) return build(first.sess);
  const message = el("p", { class: "notice", role: "alert" }, NO_ANSWER);
  const retry = el("button", { type: "button", class: "btn" }, "Retry");
  const box = el("div", { class: "wf-retry" }, message, retry);
  let busy = false; // not `disabled`, which would drop keyboard focus
  retry.addEventListener("click", async (e) => {
    if (busy) return;
    busy = true;
    message.textContent = "Trying again…";
    const next = await ask();
    busy = false;
    if (ctx.isStale?.()) return;
    if (!next) { message.textContent = NO_ANSWER; return; }
    box.remove();
    build(next.sess); // not awaited: the heading is there before a list is loaded
    if (document.activeElement && document.activeElement !== document.body) return;
    const h1 = app.querySelector("h1");
    h1.setAttribute("tabindex", "-1");
    h1.classList.toggle("kbd-focus", e.detail === 0); // a click from the keyboard has no click count; same ring rule as app.js
    h1.focus();
  });
  fail(box);
  if (!app.querySelector(".btn.primary")) retry.classList.add("primary");
}

// The whole page while the session cannot be read, for pages that show nothing without it.
export const noAnswerPage = ({ el, app, figure }, route, heading, href = "#/", label = "View saved runs") => (box) =>
  app.replaceChildren(el("section", { class: "card solo wf-placeholder", "data-route": route },
    figure("confused", "fail", 120), el("h1", {}, heading), box, el("div", { class: "wf-actions" }, el("a", { class: "btn", href }, label))));

// The cancel tokens (never the API key) are kept in sessionStorage so a reload of this tab finds its runs again and Stop still works.
const TOKEN_KEY = "robocoder.live";
const saveTokens = (list) => { try { sessionStorage.setItem(TOKEN_KEY, JSON.stringify(list)); } catch { /* storage blocked: Stop is unavailable after a reload */ } };
function savedRuns() {
  try {
    return [].concat(JSON.parse(sessionStorage.getItem(TOKEN_KEY) || "[]")).filter((t) => t && /^[0-9a-f]{48}$/.test(t.id) && typeof t.token === "string");
  } catch { return []; }
}
let probed = false;
// After a reload the module state is gone: show the runs this tab started again, finished ones too, while the server still has them.
// Only the tab holding the cancel token does so: another client's run could not be stopped here, so it is not shown as ours.
async function reattach(ctx, saved) {
  const sess = await sessionInfo().catch(() => null);
  if (!sess) return;
  const found = await Promise.all(saved.map(async (t) => ({ ...t, ...(await snapshot(t.id)) })));
  const gone = new Set(found.filter((f) => f.gone).map((f) => f.id));
  if (gone.size) saveTokens(savedRuns().filter((t) => !gone.has(t.id)));
  const back = found.filter((f) => f.snap).map(({ id, token, snap }) => newRun({
    id, status: snap.status === "queued" || snap.status === "running" ? snap.status : endStatus(snap.summary?.solved, snap.summary ? snap.summary.stopped_reason : "server_error"),
    position: Number.isInteger(snap.position) ? snap.position : null, task: String(snap.task ?? ""), tasks: snap.tasks, trials: snap.trials, agent: String(snap.provider ?? ""), model: String(snap.model ?? ""), max: Number.isInteger(snap.max_attempts) ? snap.max_attempts : 1,
  }, sess.csrf, token));
  if (!back.length) return;
  live.runs.unshift(...back);
  back.filter((r) => r.status !== "queued").forEach(follow);
  pollWaiting();
  const now = parseHash(location.hash);
  if (/^runs?$/.test(now.name) && !now.notFound) ctx.rerender();
}

// ---- helpers
export { parseHash };
const runHref = (id, a, s) => {
  const q = new URLSearchParams();
  if (a != null) q.set("a", String(a));
  if (s != null) q.set("s", String(s));
  return `#/run/${encodeURIComponent(id)}${q.toString() ? `?${q}` : ""}`;
};
const posInt = (v) => (/^[0-9]{1,6}$/.test(v ?? "") ? Number(v) : null);
const newHref = (agent, task) => `#/new?${new URLSearchParams({ agent, ...(task ? { task } : {}) })}`;

// one shape for saved and live runs
function normSaved(r) {
  const prov = r.provenance && typeof r.provenance === "object" ? r.provenance : {};
  const max = Math.max(r.attempts.length, Number.isInteger(prov.max_attempts) && prov.max_attempts > 0 ? prov.max_attempts : 0, r.attempts_used, 1);
  const attempts = r.attempts.map((a, i) => ({ ...a, attempt: a.attempt ?? i + 1, key: a.attempt ?? i + 1, state: a.passed ? "pass" : "fail" }));
  const status = r.solved ? "solved" : r.stopped_reason ? "error" : "out";
  return { id: r.run_id, saved: r, task: r.task, agent: r.agent, model: r.model, max: Math.min(max, 12), attempts, status, started: r.started_at || "" };
}
function normLive(l) {
  // the server sends no attempt_finished for an attempt cut short, so an attempt still open when its run has ended was stopped
  const many = isMany(l);
  const over = (a) => !isActive(l) || (many && (a.job !== l.job || l.ends[a.job]));
  // key: the attempt's number in links; with several trials it counts on from one trial to the next
  const all = l.attempts.map((a) => ({ ...a, key: many ? a.job * l.max + a.attempt : a.attempt, state: a.state === "run" && over(a) ? "stop" : a.state }));
  const attempts = [...new Map(all.map((a) => [a.key, a])).values()]; // the server starts an attempt again after a failed agent call
  const v = { id: l.id, live: l, task: l.task, agent: l.agent, model: l.model, max: l.max, attempts, status: l.status, position: l.position };
  return many ? { ...v, task: tasksName(l.tasks), jobs: jobList(l, attempts) } : v;
}
// One entry per trial. The server keeps only the last events of a run, so after a reload a past trial or attempt can have no record.
function jobList(l, attempts) {
  const words = { solved: "solved", out: "not solved", cancelled: "stopped" };
  return Array.from({ length: l.tasks.length * l.trials }, (_, job) => {
    const mine = attempts.filter((a) => a.job === job), end = l.ends[job];
    const status = end?.status ?? (job > l.job ? null : l.status === "solved" ? "solved" : job < l.job ? "ended" : l.status);
    const known = Math.max(end?.used ?? 0, mine.at(-1)?.attempt ?? 0, status === "ended" ? l.max : 0); // attempts up to this one did start
    return { name: jobName(l, job), status, text: status === "error" ? early(mine.at(-1)?.cause) : words[status] ?? status ?? "not started", attempts: mine, known };
  });
}
const solvedText = ({ jobs }) => `solved ${jobs.some((j) => j.status === "ended") ? "at least " : ""}${jobs.filter((j) => j.status === "solved").length} of ${jobs.length} trials`;
// What cut a run of several trials short. A trial that fails by itself does not: the others still run.
const cutText = (v) => (v.status === "cancelled" ? "stopped" : v.live.stopped_reason === "server_error" ? "stopped early" : "");
// The attempt under way, with several trials: its number within its trial, and that trial, which may have just ended.
const nowAt = (l) => ({ ended: Boolean(l.ends[l.job]), attempt: Math.max(1, l.attempts.findLast((a) => a.job === l.job)?.attempt ?? 1), name: jobName(l, Math.max(0, l.job)) });
// The number of the newest attempt of a run of one trial. Not the count: an attempt can start again, and old events can be lost.
const lastNo = (r) => Math.max(1, r.attempts.at(-1)?.attempt ?? 1);
// The cause of the agent error that ended a run of one trial.
// An earlier error that the agent recovered from is not the reason that Stop ended the run.
const lastCause = (v) => (v.saved && !/^agent_/.test(v.saved.stopped_reason) ? null : causeOf((v.saved ? v.saved.agent_errors : v.attempts)?.at(-1)));
const queueText = (v) => (v.position == null ? "starting" : `queued, position ${v.position}`);
const upper = (s) => (/^trial \d+ of \d+$/.test(s) ? `T${s.slice(1)}` : s); // "Trial 1 of 2", but a task name stays as it is
const label = (v) => (v.model && v.model !== "default" ? `${v.agent} (${v.model})` : v.agent);

function seedList(at) {
  if (Array.isArray(at.seeds) && at.seeds.length) return at.seeds.filter((s) => s && Number.isInteger(s.seed)).map((s) => ({ seed: s.seed, passed: s.passed === true }));
  if (Number.isInteger(at.clip_seed)) return [{ seed: at.clip_seed, passed: at.clip_seed_passed === true ? true : at.clip_seed_passed === false ? false : null }];
  return [];
}
// "seed 3: pole angle ... at t=12.46 s (limit 0.35)" -> {seed, t, rest}
function parseFailure(at) {
  const m = String(at.message ?? "");
  const sm = m.match(/^seed (\d+): (.*)$/s);
  const rest = sm ? sm[2] : m;
  const tm = rest.match(/\bt=([0-9]+(?:\.[0-9]+)?) ?s/);
  return { seed: sm ? Number(sm[1]) : Number.isInteger(at.clip_seed) && at.clip_seed_passed === false ? at.clip_seed : null, t: tm ? Number(tm[1]) : null, rest };
}
function diffStats(at) {
  const diff = String(at.diff_from_previous ?? "");
  if (diff) {
    const lines = diff.split("\n");
    const add = lines.filter((l) => l.startsWith("+") && !l.startsWith("+++")).length;
    const del = lines.filter((l) => l.startsWith("-") && !l.startsWith("---")).length;
    return `+${add} -${del} in controller.py`;
  }
  const code = String(at.controller_code ?? "");
  return code ? `First controller: ${code.split("\n").length - (code.endsWith("\n") ? 1 : 0)} lines in controller.py` : null;
}

// What the model answered in an attempt or a failed call. A run of this server has a file of it; a saved run keeps the counts and the code only.
function outputOf(cur, at) {
  if (cur.live) return at.output ? { attempt: at.attempt, url: at.output } : null;
  const { agent, model, reported_model } = cur.saved;
  // rows from before `stage` was recorded: these two kinds are always from before the call
  const never = at.cause?.stage === "before_model" || ["no_jail", "cli_missing"].includes(at.cause?.kind);
  return { attempt: at.attempt, data: { unsaved: true, before_model: never ? at.cause : null, agent, model, reported_model, input_tokens: at.input_tokens, output_tokens: at.output_tokens, code: at.controller_code, failure: at.message } };
}

// ---- Run screen
// Foreman reads a second attempt as a retry, so with several trials he gets the attempts of the current one only.
const foremanState = (v) => runState(v.jobs ? { ...v, attempts: v.attempts.filter((a) => a.job === v.live.job) } : v);
let shown = null; // run header on screen: {run, card, head, fm, h1, line, block}

// Re-rendering the same run keeps its header connected: detaching the SVG would restart its one-shot motions and drop focus.
function runHeader(ctx, cur, titleLine) {
  const run = cur.live || cur.saved;
  const state = foremanState(cur);
  if (shown?.run === run && shown.card.parentNode === ctx.app) {
    const { fm, h1, line } = shown;
    const changed = fm.getAttribute("data-expr") !== state.expr;
    h1.textContent = taskLabel(cur.task);
    line.textContent = titleLine;
    setForeman(fm, state);
    if (changed) {
      fm.classList.remove("foreman-hop", "foreman-droop");
      const once = { pass: "foreman-hop", fail: "foreman-droop" }[state.chest];
      if (once) fm.classList.add(once);
      if (once && !fm.getAnimations().length) fm.classList.remove(once); // motion is off: no animationend will come
    }
    return true;
  }
  const { el } = ctx;
  const fm = foreman({ ...state, size: 56 });
  fm.id = "run-foreman";
  fm.addEventListener("animationend", (e) => { if (e.target === fm) fm.classList.remove("foreman-hop", "foreman-droop"); });
  const h1 = el("h1", {}, taskLabel(cur.task));
  const line = el("p", { class: "line" }, titleLine);
  const head = el("div", { class: "runhead" }, fm, el("div", {}, h1, line));
  shown = { run, head, fm, h1, line, card: el("section", { id: "runcard", class: "card", "aria-label": "Run" }, head) };
  return false;
}

// Status text and Stop for one live run. One node for the whole run: role=status is only announced when text changes in place,
// and Stop keeps focus when the run moves up the queue or starts.
function liveBlock(el, r) {
  const strong = el("strong", {});
  const step = el("span", { class: "step" });
  const dot = el("span", { "aria-hidden": "true" });
  const stop = el("button", { type: "button", class: "btn", id: "btn-stop" });
  const set = (n, text) => { if (n.textContent !== text) n.textContent = text; };
  const update = () => {
    const waiting = r.status === "queued";
    dot.className = waiting ? "mark-wait" : "dot";
    const now = isMany(r) && !waiting ? nowAt(r) : null;
    set(strong, now?.ended ? `${upper(now.name)} has ended.` : now ? `${upper(now.name)}: attempt ${now.attempt} is running.` : !waiting ? `Attempt ${lastNo(r)} is running.` : r.position == null ? "Starting." : `Queued, position ${r.position}.`);
    set(step, r.stopping ? "Stopping…" : r.phase === "lost" ? "Lost the connection to the server."
      : waiting ? (r.position == null ? "Waiting for the server…" : "It starts when the runs ahead of it end.")
      : r.phase === "evaluating" ? "Running seeds in the sandbox…" : r.phase === "writing" ? "The agent is writing the controller…" : "Waiting for the next attempt…");
    set(stop, r.stopping ? "Stopping…" : "Stop");
    stop.disabled = r.stopping;
  };
  stop.addEventListener("click", () => {
    r.stopping = true;
    update();
    fetch(`/api/runs/${r.id}/cancel`, { method: "POST", headers: { "Content-Type": "application/json", "X-CSRF-Token": r.csrf, "X-Cancel-Token": r.cancelToken }, body: "{}" })
      .then((res) => { if (!res.ok) throw new Error(String(res.status)); })
      .catch(() => { r.stopping = false; update(); step.textContent = "Could not stop the run. Try Stop again."; });
  });
  return { node: el("div", { id: "live" }, dot, el("div", { class: "txt", role: "status" }, strong, step), stop), update };
}

// The 3D foreman above the runs list, on every view that has the list (docs/FRONTEND.md, "Where foreman stands"), in the state
// of the run shown. One node for the whole session, so a re-render or a change of run neither reloads the model nor opens another WebGL context.
let home = null; // {host, foreman}
function homeForeman(el, cur) {
  if (!home) {
    const host = el("div", { id: "home-foreman" }, el("img", { src: "mascot/foreman-default.png", alt: "", loading: "lazy" }));
    home = { host, foreman: mountForeman3d(host) };
  }
  home.foreman.setState(foremanState(cur));
  return home.host;
}

// The robot of a task, in place of a missing clip. The host is kept, so a live run's updates do not restart it. It stays a
// picture on home, and during a live run: without a GPU, loading the scene would hold up the status.
let robot = null; // {name, host}
function taskRobot(el, task, moving) {
  const name = taskScene(task);
  if (!name) return [];
  const make = () => el("div", { class: "scene3d", "aria-hidden": "true" }, el("img", { src: `scenes/${name}.png`, alt: "" }));
  if (moving && robot?.name !== name) robot = { name, host: make() };
  if (moving) showScene(robot.host, name);
  return [moving ? robot.host : make(), el("p", { class: "muted" }, "Illustration of the task, not this attempt.")];
}

// Why the stage has no video. A browser run says so itself (robocoder/runs.py explain_no_clip); a saved run keeps no reason.
function noClip(el, cur, at) {
  const text = (t) => [el("p", {}, t)];
  if (!cur.live) return text("No video for this attempt. None was saved with this run.");
  if (!at || at.state === "run") return text(isActive(cur) ? "The video appears here when the attempt has been graded." : "No video: no attempt was graded.");
  if (at.state === "stop") return text("No video for this attempt. It was stopped before it was graded.");
  if (at.error) return text("No video for this attempt. It ended before a controller was graded.");
  const why = at.no_clip;
  if (typeof why?.headline !== "string") return text("No video for this attempt.");
  return [...text(`No video for this attempt. ${why.headline}`), ...(why.fix ? [el("p", { class: "fix" }, String(why.fix))] : []),
    ...(why.detail ? [el("details", {}, el("summary", {}, "Details"), el("p", {}, el("code", {}, String(why.detail))))] : [])];
}

// Redrawing the run list or the trials must not drop keyboard focus from the link it is on.
function keepRowFocus(root, redraw) {
  const href = document.activeElement?.closest("#runlist a, #strip a")?.getAttribute("href");
  redraw();
  if (href) [...root.querySelectorAll("a")].find((a) => a.getAttribute("href") === href)?.focus({ preventScroll: true });
}

function runScreen(ctx, id, params) {
  const { el, runs, baseUrl, sameOriginUrl } = ctx;
  ctx.setNav("runs");
  const saved = runs.map(normSaved).reverse().sort((a, b) => (a.started < b.started ? 1 : a.started > b.started ? -1 : 0));
  const allItems = () => [...live.runs.map(normLive).reverse(), ...saved];
  const items = allItems();
  if (!items.length) {
    const demo = el("button", { type: "button", class: "btn" }, "Try a demo");
    demo.addEventListener("click", () => { location.hash = "#/start"; });
    ctx.app.replaceChildren(el("section", { class: "card solo", id: "no-runs" }, ctx.figure("sleepy", "idle", 120), el("h1", {}, "No runs yet."),
      el("div", { class: "wf-actions" }, el("a", { class: "btn primary", href: "#/new" }, "New run"), demo)));
    return;
  }
  if (id === "live") live.alias ??= live.runs.at(-1) ?? null;
  const cur = items.find((x) => (id === "live" ? x.live && x.live === live.alias : x.id === id)) || (id == null ? items[0] : null);
  if (!cur) {
    ctx.app.replaceChildren(el("section", { class: "card solo" }, ctx.figure("confused", "fail", 120), el("h1", {}, `No run ${id}`), el("a", { class: "btn", href: "#/" }, "Back to runs")));
    return;
  }
  const here = id ?? cur.id; // links within this run keep its path, so they do not count as a new page
  if (cur.live && isActive(cur)) follow(cur.live);
  const mark = (v) => v.status === "running" ? el("span", { class: "mark-run", role: "img", "aria-label": "Running" })
    : v.status === "queued" ? el("span", { class: "mark-wait", role: "img", "aria-label": v.position == null ? "Starting" : "Queued" })
    : v.status === "solved" ? el("span", { class: "mark-ok", role: "img", "aria-label": "Solved" }, "✓") : el("span", { class: "mark-bad", role: "img", "aria-label": "Failed" }, "×");
  const nowText = ({ ended, name, attempt }, max) => (ended ? `${name} has ended` : `${name}, attempt ${attempt} of ${max}`);
  const stateText = (v) => v.live?.phase === "lost" && isActive(v) ? "connection lost" : v.jobs && v.status === "running" ? nowText(nowAt(v.live), v.max)
    : v.jobs && v.status !== "queued" ? [cutText(v), solvedText(v)].filter(Boolean).join(", ") : v.status === "running" ? `attempt ${lastNo(v)} of ${v.max}` : v.status === "queued" ? queueText(v)
    : v.status === "solved" ? `solved in ${v.saved ? v.saved.attempts_used : lastNo(v)}` : v.status === "error" ? early(lastCause(v)) : v.status === "cancelled" ? "stopped" : "failed";
  const rows = (vs) => vs.map((v) => el("li", {}, el("a", { href: runHref(v.id), ...(v.id === cur.id ? { "aria-current": "true" } : {}) },
    mark(v), el("span", { class: labelClass("task", taskLabel(v.task)) }, taskLabel(v.task)), el("span", { class: "sub" }, `${label(v)}, ${stateText(v)}`))));
  const ul = el("ul", {}, ...rows(items));
  const old = document.getElementById("runlist");
  const wasOpen = Boolean(old?.classList.contains("open")); // app.js closes the drawer before it goes to another page, not before a redraw
  const scrolled = old?.querySelector("ul").scrollTop ?? 0;
  const list = el("nav", { id: "runlist", "aria-label": "Runs", class: wasOpen ? "open" : "" }, homeForeman(el, cur), ul,
    el("a", { class: "all", href: "#/leaderboard" }, "All runs"));

  // selected attempt
  const attemptNos = cur.attempts.map((a) => a.key);
  let sel = posInt(params.get("a"));
  if (sel == null || !attemptNos.includes(sel)) sel = attemptNos.length ? attemptNos[attemptNos.length - 1] : null;
  const at = cur.attempts.find((a) => a.key === sel) || null;

  const finished = !isActive(cur);
  const now = cur.jobs && nowAt(cur.live);
  const titleLine = now && cur.status === "running" ? `${label(cur)} ${now.ended ? `has finished ${now.name}` : `is on attempt ${now.attempt} of ${cur.max} (${now.name})`}.`
    : now && finished ? `${label(cur)} ${{ stopped: "was stopped. It ", "stopped early": "stopped early. It " }[cutText(cur)] ?? ""}${solvedText(cur)}.`
    : cur.status === "running" ? `${label(cur)} is ${cur.attempts.length && lastNo(cur) >= cur.max ? "on its last attempt" : `on attempt ${lastNo(cur)} of ${cur.max}`}.`
    : cur.status === "queued" ? `${label(cur)} is ${queueText(cur)}.`
    : cur.status === "solved" ? `${label(cur)} solved the task on attempt ${cur.saved ? cur.saved.attempts_used : lastNo(cur)}.`
    : cur.status === "error" ? `${label(cur)} stopped before the task was solved.` : cur.status === "cancelled" ? `${label(cur)} was stopped.` : `${label(cur)} ran out of attempts.`;
  const tile = (n, attempts = cur.attempts, known = 0) => {
    const a = attempts.find((x) => x.attempt === n);
    if (!a) return el("li", {}, el("span", { class: "t-idle", role: "img", "aria-label": `Attempt ${n}, ${n <= known ? "no record" : "not started"}` }, String(n)));
    const st = a.state === "pass" ? "passed" : a.state === "run" ? "running" : a.state === "stop" ? "stopped" : "failed";
    const glyph = a.state === "pass" ? "✓" : a.state === "run" ? "…" : a.state === "stop" ? "–" : "×";
    const showing = a.key === sel;
    return el("li", {}, el("a", { class: a.state === "stop" ? "t-idle" : `t-${a.state}`, href: runHref(here, a.key), ...(showing ? { "aria-current": "step" } : {}), "aria-label": `Attempt ${n}, ${st}${showing ? ", showing" : ""}` },
      el("span", { "aria-hidden": "true" }, `${n} ${glyph}`)));
  };
  const tiles = (...of) => Array.from({ length: cur.max }, (_, i) => tile(i + 1, ...of));
  const groups = cur.jobs?.map((j, i) => el("div", { role: "group", "aria-labelledby": `trial-${i}` },
    el("p", { class: "trial-name", id: `trial-${i}` }, `${upper(j.name)}: ${j.text}`), el("ol", {}, ...tiles(j.attempts, j.known))));

  // result block
  const result = el("div", { id: "result" });
  const seeds = at ? seedList(at) : [];
  const fail = at && at.state === "fail" ? parseFailure(at) : null;
  if (!at) {
    result.append(el("h2", {}, finished ? "No attempts were graded." : "Waiting for the first attempt…"));
  } else if (at.state === "run") {
    result.append(el("h2", {}, `Attempt ${at.attempt} is running`));
  } else if (at.state === "stop") {
    result.append(el("h2", {}, `Attempt ${at.attempt} was stopped`), el("p", {}, "It ended before it was graded."));
  } else {
    const k = seeds.length, p = seeds.filter((s) => s.passed).length;
    const heading = at.state === "pass" ? (k ? `Attempt ${at.attempt} passed all ${k} seeds` : `Attempt ${at.attempt} passed`) : k ? `Attempt ${at.attempt} passed ${p} of ${k} seeds` : `Attempt ${at.attempt} failed`;
    result.append(el("div", { class: "result-head" }, el("h2", {}, heading), outputButton(el, outputOf(cur, at), "btn-output", "Model output")));
    if (typeof at.explanation === "string" && at.explanation.trim()) result.append(el("p", { id: "explanation" }, at.explanation));
    const sum = diffStats(at);
    if (sum) result.append(el("p", { class: "mono summary" }, sum));
    if (at.state === "fail") {
      const head = fail.seed != null ? `Seed ${fail.seed} failed${fail.t != null ? ` at ${fail.t} s` : ""}` : seeds.some((s) => !s.passed) ? "A seed failed" : "Held-out seeds failed";
      if (at.error) {
        const c = at.cause ?? { headline: "The agent call failed.", fix: "Open the details for the exact error.", detail: at.message };
        result.append(el("div", { class: "callout", role: "alert" }, ...errorText(el, `${cur.id} ${at.key}`, { ...c, detail: [c.detail, `code: ${at.error}`].filter(Boolean).join("\n") }, outputOf(cur, at))));
      }
      else result.append(el("div", { class: "callout" }, el("strong", {}, head), el("code", {}, fail.rest || (at.failure_reasons || []).join(", ") || "No details were recorded.")));
    } else if (at.heldout_passed === true) {
      result.append(el("p", { class: "heldout-line" }, Number.isInteger(at.heldout_total) && at.heldout_total > 0 && Number.isFinite(at.heldout_pass_rate)
        ? `Passed ${Math.round(at.heldout_pass_rate * at.heldout_total)} of ${at.heldout_total} held-out seeds` : "Passed held-out seeds"));
    }
  }
  if (cur.jobs && at) result.firstChild.after(el("p", { class: "muted" }, upper(cur.jobs[at.job].name)));
  if (cur.status === "error" && cur.saved) {
    const errs = cur.saved.agent_errors || [];
    const e = errs[errs.length - 1];
    const why = ctx.REASON_LABELS[cur.saved.stopped_reason] || cur.saved.stopped_reason;
    const c = lastCause(cur);
    result.append(el("div", { class: "callout", id: "agent-error" }, ...(c ? errorText(el, cur.id, { ...c, detail: `${c.detail}\ncode: ${e.reason}` }, outputOf(cur, e))
      : [el("strong", {}, `The agent stopped: ${why}. This is not a controller failure.`), el("code", {}, e ? e.message : "No error text was recorded."), e ? outputButton(el, outputOf(cur, e), "btn-output-details", "Show the model output") : ""]),
      el("p", {}, el("a", { class: "btn", href: newHref(cur.agent, cur.task) }, "Resume run"))));
  }

  if (cur.live && finished && cur.agent === "scripted") result.append(demoNext(el, cur.live.task));

  // simulator
  const sim = el("section", { id: "sim", class: "card", "aria-label": "Simulator" });
  const stage = el("div", { id: "stage" });
  const playbtn = el("button", { type: "button", id: "playbtn", "aria-label": "Play", "data-state": "paused" });
  const scrub = el("input", { type: "range", id: "scrub", min: "0", max: "1000", value: "0", step: "1", "aria-label": "Time" });
  const timeread = el("span", { id: "timeread" }, "0.00 of 0 s");
  const seedBox = el("div", { id: "seeds", role: "group", "aria-label": "Seeds" });
  const url = at && at.clip && baseUrl ? sameOriginUrl(at.clip, baseUrl) : null;
  let video = null;
  if (url && at.clip_gif) { // no ffmpeg on the server. Under reduced motion nothing moves until Play is pressed.
    const picture = el("img", { class: "clip", src: url.href, width: "320", height: "240", alt: "Attempt clip" });
    const show = (on) => { picture.hidden = !on; playbtn.setAttribute("data-state", on ? "playing" : "paused"); playbtn.setAttribute("aria-label", on ? "Pause" : "Play"); };
    show(!matchMedia("(prefers-reduced-motion: reduce)").matches);
    playbtn.addEventListener("click", () => show(picture.hidden));
    scrub.disabled = true;
    stage.append(el("div", { class: "empty" }, picture, el("p", {}, `This is a moving picture, not a video. ${at.no_clip?.headline ?? ""}`), el("p", { class: "fix" }, at.no_clip?.fix ?? "")));
    if (Number.isInteger(at.clip_seed)) stage.append(el("span", { class: "chip" }, `Clip shows seed ${at.clip_seed}`));
  } else if (url) {
    video = el("video", { preload: "metadata", src: url.href, muted: "", playsinline: "", "aria-label": "Attempt clip" });
    stage.append(video);
    if (Number.isInteger(at.clip_seed)) stage.append(el("span", { class: "chip" }, `Clip shows seed ${at.clip_seed}`));
  } else {
    const metrics = at ? [dur2(at.agent_seconds) && `agent ${dur2(at.agent_seconds)}`, dur2(at.eval_seconds) && `eval ${dur2(at.eval_seconds)}`, Number.isFinite(at.score) ? `partial credit ${ctx.pct(at.score)}` : null, Number.isFinite(at.cost_usd) ? `$${at.cost_usd.toFixed(2)}` : null].filter(Boolean) : [];
    stage.append(el("div", { class: "empty", id: "no-clip" }, ...taskRobot(el, cur.jobs ? jobTask(cur.live, at?.job ?? 0) : cur.task, id != null && !live.runs.some(isActive)), ...noClip(el, cur, at), metrics.length ? el("p", { class: "metrics" }, metrics.join(" · ")) : null));
    playbtn.disabled = true;
    scrub.disabled = true;
  }
  // selected seed: URL, else the failing seed, else the clip seed, else the first
  let selSeed = posInt(params.get("s"));
  if (selSeed == null || !seeds.some((s) => s.seed === selSeed)) {
    selSeed = (fail && seeds.some((s) => s.seed === fail.seed) ? fail.seed : null) ?? (at && seeds.some((s) => s.seed === at.clip_seed) ? at.clip_seed : null) ?? (seeds[0] ? seeds[0].seed : null);
  }
  for (const s of seeds) {
    const b = el("button", { type: "button", class: s.passed === true ? "p" : s.passed === false ? "f" : "", "aria-pressed": String(s.seed === selSeed), "aria-label": `Seed ${s.seed}, ${s.passed === true ? "passed" : s.passed === false ? "failed" : "not graded"}` }, `${s.seed}`);
    b.addEventListener("click", () => { location.hash = runHref(here, sel, s.seed); });
    seedBox.append(b);
  }
  if (video) {
    const sync = () => {
      const d = video.duration;
      if (Number.isFinite(d) && d > 0) { scrub.value = String(Math.round((video.currentTime / d) * 1000)); timeread.textContent = `${video.currentTime.toFixed(2)} of ${Number(d.toFixed(1))} s`; }
    };
    video.addEventListener("timeupdate", sync);
    video.addEventListener("loadedmetadata", () => {
      if (fail && fail.t != null && (fail.seed == null || fail.seed === at.clip_seed) && Number.isFinite(video.duration)) video.currentTime = Math.min(fail.t, video.duration);
      sync();
    });
    const setState = () => { playbtn.setAttribute("data-state", video.paused ? "paused" : "playing"); playbtn.setAttribute("aria-label", video.paused ? "Play" : "Pause"); };
    video.addEventListener("play", setState);
    video.addEventListener("pause", setState);
    playbtn.addEventListener("click", () => { if (video.paused) video.play().catch(() => {}); else video.pause(); });
    scrub.addEventListener("input", () => { if (Number.isFinite(video.duration)) video.currentTime = (Number(scrub.value) / 1000) * video.duration; });
  }
  sim.append(stage, el("div", { id: "controls" }, playbtn, scrub, timeread, seedBox));
  // panels over the simulator (not modals)
  const panel = (pid, title) => {
    const close = el("button", { type: "button", class: "btn", "aria-label": `Close ${title.toLowerCase()}` }, "Close");
    const body = el("div", { class: "body" });
    const p = el("div", { class: "panel", id: pid, role: "region", "aria-label": title, hidden: "" }, el("header", {}, el("h2", {}, title), close), body);
    return { p, body, close };
  };
  const codeP = panel("panel-code", "Code changes");
  const fbP = panel("panel-feedback", "Feedback");
  const open = (P, opener, fill) => {
    for (const Q of [codeP, fbP]) Q.p.hidden = true;
    fill();
    P.p.hidden = false;
    P.close.focus();
    const hide = () => { P.p.hidden = true; opener.focus(); };
    P.close.onclick = hide;
    P.p.onkeydown = (e) => { if (e.key === "Escape") hide(); };
  };
  sim.append(codeP.p, fbP.p);

  const actions = el("div", { id: "actions" });
  if (at && at.state !== "run" && (at.diff_from_previous || at.controller_code)) {
    const b = el("button", { type: "button", class: "btn", id: "btn-code" }, "View code changes");
    b.addEventListener("click", () => open(codeP, b, () => codeP.body.replaceChildren(at.diff_from_previous ? ctx.diffView(at.diff_from_previous) : el("pre", {}, at.controller_code))));
    actions.append(b);
  }
  const fbUrl = at && typeof at.feedback === "string" && FEEDBACK_RE.test(at.feedback) && baseUrl ? sameOriginUrl(at.feedback, baseUrl) : null;
  if (fbUrl) {
    const b = el("button", { type: "button", class: "btn", id: "btn-feedback" }, "Read feedback");
    let fbSeq = 0; // only the newest request may write into the panel
    b.addEventListener("click", () => open(fbP, b, () => {
      const mine = ++fbSeq;
      fbP.body.replaceChildren(el("p", { class: "muted" }, "Loading…"));
      fetch(fbUrl).then((r) => (r.ok ? r.text() : Promise.reject(new Error(String(r.status))))).then((t) => { if (mine === fbSeq) fbP.body.replaceChildren(el("pre", {}, t)); },
        () => { if (mine === fbSeq) fbP.body.replaceChildren(el("p", { class: "error" }, "Could not load the feedback file. Check that results/ is served next to the data file.")); });
    }));
    actions.append(b);
  }
  if (cur.status === "out") actions.append(el("a", { class: "btn primary", href: newHref(cur.agent, (cur.live ?? cur).task) }, "Start a new run"));

  const kept = runHeader(ctx, cur, titleLine);
  const { card, head } = shown;
  const block = cur.live && isActive(cur) ? (shown.block ??= liveBlock(el, cur.live)) : null;
  // With several trials the strip is a scroll box, one node for the whole run, so an update keeps its scroll position and focus.
  const strip = !groups ? el("ol", { id: "strip" }, ...tiles())
    : (shown.trials ??= el("div", { id: "strip", class: "trials", role: "region", "aria-label": "Attempts by task and trial", tabindex: "0" }));
  for (const n of [...card.children]) if (n !== head && n !== block?.node && n !== shown.trials) n.remove();
  if (strip.parentNode !== card) head.after(strip);
  strip.after(result, actions);
  if (groups) keepRowFocus(strip, () => strip.replaceChildren(...groups));
  if (block) {
    block.update();
    if (block.node.parentNode !== card) card.append(block.node);
  }
  // The shown run redraws the screen; any other live run only changes its row in the list, so Stop, panels and the clip are left alone.
  const runKey = (r) => [r.id, r.status, r.position, r.phase === "lost", r.job, Object.keys(r.ends).length, ...r.attempts.map((a) => a.state)].join();
  const ownKey = () => (cur.live ? runKey(cur.live) : "");
  const listKey = () => live.runs.map(runKey).join("|");
  const drawn = ownKey();
  let listed = listKey();
  const fn = () => {
    if (!list.isConnected) { live.listeners.delete(fn); return; }
    if (ownKey() !== drawn) { live.listeners.delete(fn); ctx.rerender(); return; }
    if (listKey() !== listed && press) press.over.then(fn);
    else if (listKey() !== listed) {
      listed = listKey();
      keepRowFocus(ul, () => ul.replaceChildren(...rows(allItems())));
    }
    block?.update();
  };
  live.listeners.add(fn);
  if (kept) {
    keepRowFocus(list, () => card.previousElementSibling.replaceWith(list));
    card.nextElementSibling.replaceWith(sim);
  } else if (wasOpen) keepRowFocus(list, () => ctx.app.replaceChildren(list, card, sim));
  else ctx.app.replaceChildren(list, card, sim);
  if (kept || wasOpen) ul.scrollTop = scrolled;
  if (groups && shown.sel !== sel) { // show the tile of the attempt on screen, moving only the box, not the page
    const tileNow = strip.querySelector("[aria-current=step]")?.closest("[role=group]");
    if (tileNow) strip.scrollTop += tileNow.getBoundingClientRect().top - strip.getBoundingClientRect().top - strip.clientHeight / 3;
    shown.sel = sel;
  }
  // Left and right arrows move between attempts (one handler at a time, removed when another screen renders)
  keyHandler = (e) => {
    const curName = parseHash(location.hash).name;
    if (curName !== "run" && curName !== "runs") return; // screens that return before route() leave this attached
    if (e.altKey || e.ctrlKey || e.metaKey || e.shiftKey || /^(INPUT|SELECT|TEXTAREA)$/.test(e.target.tagName)) return;
    const i = attemptNos.indexOf(sel);
    const next = e.key === "ArrowLeft" ? attemptNos[i - 1] : e.key === "ArrowRight" ? attemptNos[i + 1] : null;
    if (next != null) { e.preventDefault(); location.hash = runHref(here, next); }
  };
  addEventListener("keydown", keyHandler);
}

// ---- Leaderboard screen
// lazy: the leaderboard works without it
const mountSubmissions = (box, ctx) => import("./pages/submissions.js").then((m) => m.mountSubmissions(box, ctx.dataUrl), () => {});
function leaderboardScreen(ctx, params) {
  const { el, runs } = ctx;
  ctx.setNav("leaderboard");
  if (!runs.length) {
    const lb = el("div", { id: "lb", class: "card" });
    ctx.app.replaceChildren(el("section", { class: "card solo", id: "no-results" }, ctx.figure("sleepy", "idle", 120), el("h1", {}, "No results yet."), el("a", { class: "btn primary", href: "#/new" }, "Start a run")), lb);
    mountSubmissions(lb, ctx);
    return;
  }
  const conds = ctx.gate(runs);
  const passing = conds.filter((c) => c.met).length;
  const ranked = passing === conds.length;
  const stats = ctx.agentStats(runs);
  if (ranked) { // the same rank as in the ranking table; agents that are not in it stay last, in the overall order
    const rank = new Map(ctx.rankingEntries(runs).map((e, i) => [e.a, i]));
    stats.sort((x, y) => (rank.get(x.a) ?? rank.size) - (rank.get(y.a) ?? rank.size));
  }
  const selected = stats.find((s) => s.a === params.get("agent")) || stats[0];

  const dl = el("a", { class: "btn", id: "download", href: ctx.dataUrl ? ctx.dataUrl.href : "#", download: "index.json" }, "Download results");
  const fm = foreman({ chest: ranked ? "pass" : "idle", size: 40, label: false });
  fm.id = "lb-foreman";
  const blocks = [el("div", { class: "titlerow" }, el("div", {}, el("div", { class: "lbhead" }, fm, el("h1", {}, "Leaderboard")), el("p", { class: "sub" }, "Which agents can write controllers that work, including on seeds they never saw.")), dl)];
  if (!ranked) {
    blocks.push(el("section", { id: "gate", "aria-label": "Integrity gate" },
      el("h2", {}, "Not ranked yet"),
      el("p", {}, `Rankings start when all ${conds.length} integrity checks pass. ${passing} pass so far.`),
      el("div", { class: "meter", role: "img", "aria-label": `${passing} of ${conds.length} checks passing` }, ...conds.map((c) => el("i", c.met ? { class: "on" } : {}))),
      el("details", {}, el("summary", {}, "See what’s missing"),
        el("ul", {}, ...conds.map((c) => el("li", { class: c.met ? "met" : "unmet", "data-cond": c.id }, `${c.met ? "Passing" : "Not yet"}: ${c.label}. `, el("span", { class: "d" }, c.detail)))))));
  }
  const dash = () => el("span", { class: "faint" }, "—");
  const costCell = (s) => (s === "unknown" ? el("span", { class: "faint" }, "Not recorded") : s === "no solves" ? dash() : s);
  const heads = [...(ranked ? ["Rank"] : []), "Agent", "Solved", "Pass rate", "Avg attempts", "Median time", "Cost per solve", "Held-out"];
  const numericFrom = ranked ? 3 : 2;
  const rowEl = (s, i) => {
    const tr = el("tr", { "aria-selected": String(s === selected), "data-agent": s.a },
      ...(ranked ? [el("td", {}, el("span", {}, String(i + 1)))] : []),
      el("td", { class: "agent" }, el("a", { href: `#/leaderboard?agent=${encodeURIComponent(s.a)}` }, s.a)),
      el("td", {}, el("span", {}, `${s.solved} of ${s.attempted}`)),
      el("td", { class: "r" }, el("span", {}, s.passRate == null ? dash() : ctx.pct(s.passRate))),
      el("td", { class: "r" }, el("span", {}, s.meanAtt == null ? dash() : ctx.fmtNum(s.meanAtt))),
      el("td", { class: "r" }, el("span", {}, dur2(s.medWall) ?? dash())),
      el("td", { class: "r" }, el("span", {}, costCell(s.costPer))),
      el("td", { class: "r" }, el("span", {}, s.ho == null ? dash() : ctx.pct(s.ho))));
    tr.addEventListener("click", (e) => { if (!e.target.closest("a")) location.hash = `#/leaderboard?agent=${encodeURIComponent(s.a)}`; });
    return tr;
  };
  blocks.push(el("section", {}, el("h2", {}, "Agents"),
    el("div", { class: "scroller pad" }, el("table", { class: "tbl", id: "agents" }, el("thead", {}, el("tr", {}, ...heads.map((h, i) => el("th", { scope: "col", ...(i >= numericFrom ? { class: "r" } : {}) }, h)))),
      el("tbody", {}, ...stats.map(rowEl)))), el("p", { class: "muted", id: "order-note" }, ranked ? ctx.RANKING_RULE : ctx.ORDER_NOTE)));

  // By task
  const tasks = [...new Set(runs.map((r) => r.task))].sort();
  const plural = (n) => `${n} attempt${n === 1 ? "" : "s"}`;
  const grid = el("table", { id: "bytask" }, el("thead", {}, el("tr", {}, el("th", { class: "agent", scope: "col" }, "Agent"), ...tasks.map((t) => el("th", { scope: "col", class: labelClass("", taskLabel(t)), title: taskLabel(t) }, taskLabel(t))))),
    el("tbody", {}, ...stats.map((s) => el("tr", {}, el("td", { class: "agent", title: s.a }, s.a), ...tasks.map((t) => {
      const rs = s.runs.filter((r) => r.task === t);
      if (!rs.length) return el("td", {}, el("span", { class: "sq s-none", role: "img", "aria-label": `${s.a}, ${taskLabel(t)}: not run` }));
      const { run } = ctx.cellInfo(rs);
      const inc = ctx.isIncomplete(run);
      const nm = inc ? `${s.a}, ${taskLabel(t)}: incomplete, ${ctx.REASON_LABELS[run.stopped_reason] || run.stopped_reason}` : run.solved ? `${s.a}, ${taskLabel(t)}: solved in ${plural(run.attempts_used)}` : `${s.a}, ${taskLabel(t)}: failed after ${plural(run.attempts_used)}`;
      return el("td", {}, el("a", { class: inc ? "s-warn" : run.solved ? "s-ok" : "s-bad", href: runHref(run.run_id), "aria-label": nm, title: nm },
        el("span", { "aria-hidden": "true" }, inc ? "!" : run.solved ? String(run.attempts_used) : "×")));
    })))));
  const maxV = new Map();
  for (const r of runs) if (Number.isFinite(r.task_version)) maxV.set(r.task, Math.max(maxV.get(r.task) ?? 0, r.task_version));
  const older = runs.filter((r) => Number.isFinite(r.task_version) && r.task_version < maxV.get(r.task)).length;
  const regrade = [];
  if (older) {
    const hint = el("p", { id: "regrade-hint", class: "muted", hidden: "" }, "The viewer is read-only. Run ", el("code", {}, "robocoder regrade"), " in your terminal, then reload this page.");
    const rb = el("button", { type: "button", class: "btn", id: "regrade" }, "Regrade");
    rb.addEventListener("click", () => { hint.hidden = !hint.hidden; });
    regrade.push(el("p", { class: "regrade", id: "regrade-note" }, `${older} run${older === 1 ? " was" : "s were"} graded under older task rules.`, rb), hint);
  }
  blocks.push(el("section", {}, el("h2", {}, "By task"), el("div", { class: "scroller" }, grid),
    el("p", { class: "legend" }, el("span", {}, el("i", { class: "s-ok" }), "Solved, number is attempts"), el("span", {}, el("i", { class: "s-bad" }), "Failed ×"), el("span", {}, el("i", { class: "s-none" }), "Not run")), ...regrade));
  const main = el("section", { id: "lb", class: "card", "aria-label": "Leaderboard" }, ...blocks);

  // selected agent
  const first = selected.runs[0];
  const adapter = `${ADAPTERS[first.agent] || first.agent}, ${ADAPTERS[first.agent] ? "built-in adapter" : "custom adapter"}`;
  const n = selected.attempted, c = selected.solved;
  const [lo, hi] = n ? ctx.wilson(c, n) : [0, 1];
  const words = !n ? "No complete trials yet." : n < 30 ? `With this few trials the true rate could be anywhere from ${ctx.pct(lo)} to ${ctx.pct(hi)}.` : `The true rate is likely between ${ctx.pct(lo)} and ${ctx.pct(hi)}.`;
  const mine = [...selected.runs].sort((a, b) => ((a.started_at || "") < (b.started_at || "") ? 1 : -1));
  const rowRun = (r) => el("li", {}, el("a", { href: runHref(r.run_id) },
    r.solved ? el("span", { class: "mark-ok", role: "img", "aria-label": "Solved" }, "✓") : el("span", { class: "mark-bad", role: "img", "aria-label": "Failed" }, "×"),
    el("span", { class: labelClass("t", taskLabel(r.task)) }, taskLabel(r.task)), el("span", { class: "n" }, plural(r.attempts_used))));
  const per = (v) => (v === "unknown" ? "Not recorded" : v === "no solves" ? "—" : v);
  const side = el("aside", { id: "agentpanel", class: "card", "aria-label": "Selected agent" },
    el("div", {}, el("h2", {}, selected.a), el("p", { class: "adapter" }, adapter)),
    el("div", {}, el("div", { class: "big" }, selected.passRate == null ? "—" : ctx.pct(selected.passRate)), el("p", { class: "ci" }, words)),
    el("dl", {}, el("dt", {}, "Cost per solve"), el("dd", {}, per(selected.costPer)), el("dt", {}, "Tokens per solve"), el("dd", {}, per(selected.tokPer))),
    el("ul", {}, ...mine.map(rowRun)),
    el("a", { class: "btn primary", href: newHref(first.agent) }, `Run ${first.agent} on more tasks`));
  ctx.app.replaceChildren(main, side);
  mountSubmissions(main, ctx);
}

let keyHandler = null;
let routeSeq = 0;
export function leave() {
  routeSeq += 1;
  live.alias = null;
  if (keyHandler) { removeEventListener("keydown", keyHandler); keyHandler = null; }
  live.listeners.clear();
}
export async function route(hash, ctx) {
  const r = parseHash(hash);
  const seq = ++routeSeq;
  const stale = () => seq !== routeSeq || Boolean(ctx.isStale?.());
  if (r.name !== "run" || r.id !== "live") live.alias = null;
  if (!probed) { probed = true; const saved = savedRuns(); if (saved.length) reattach(ctx, saved); }
  if (keyHandler) { removeEventListener("keydown", keyHandler); keyHandler = null; }
  live.listeners.clear();
  ctx.setNav(r.entry ? r.entry.nav : null);
  if (r.notFound) return renderNotFound(ctx);
  if (r.entry && typeof r.entry.load === "function") {
    const mod = await r.entry.load();
    if (stale()) return;
    const renderPage = mod.render || mod.default;
    return await renderPage(ctx, r, stale);
  }
  if (r.name === "leaderboard") return leaderboardScreen(ctx, r.params);
  if (r.entry && r.entry.placeholder) return renderPlaceholder(ctx, r, withSession);
  while (press) {
    await press.over;
    if (stale()) return;
  }
  return runScreen(ctx, r.name === "run" ? r.id : null, r.params);
}
