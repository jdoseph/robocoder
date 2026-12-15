// robocoder Workbench (version B): shared shell routes, Run screen, Leaderboard screen, new-run form.
// Spec: docs/design/workbench-B.md. Safety: no inline script/style, every string goes in as a text node (el()), same-origin URLs only.
// Hash routes: #/ (newest run), #/run/<id>?a=<attempt>&s=<seed>, #/run/live, #/leaderboard?agent=<key>, #/new?agent=&task=.

const ADAPTERS = { claude: "Claude Code", agy: "Antigravity CLI", generic: "Generic command", http_llm: "HTTP LLM", scripted: "Scripted baseline" };
const FEEDBACK_RE = /^feedback\/[0-9A-Za-z_.-]+\.md$/;
const dur2 = (x) => {
  if (x == null || !Number.isFinite(x)) return null;
  const s = Math.round(x);
  return s >= 60 ? `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, "0")}s` : `${s}s`;
};

// ---- live run (POST /api/runs under `robocoder serve`); module state survives re-renders. The API key is never stored here.
const live = { run: null, es: null, cancelToken: null, stopping: false, listeners: new Set() };
const notify = () => [...live.listeners].forEach((f) => f());

function liveEnd() {
  if (live.es) { live.es.close(); live.es = null; }
}

function onLiveEvent(type, d) {
  const r = live.run;
  if (!r) return;
  const cur = () => r.attempts[r.attempts.length - 1];
  if (type === "run_started") Object.assign(r, { task: d.task ?? r.task, agent: d.agent ?? r.agent, model: d.model ?? r.model, max: d.max_attempts ?? r.max });
  else if (type === "attempt_started") { r.attempts.push({ attempt: d.attempt ?? r.attempts.length + 1, state: "run", passed: null }); r.phase = "writing"; }
  else if (type === "agent_done") r.phase = "evaluating";
  else if (type === "eval_done" && cur()) cur().seeds = Array.isArray(d.seeds) ? d.seeds.filter((s) => s && typeof s === "object").map((s) => ({ seed: s.seed, passed: s.passed === true, failure_reason: s.failure_reason ?? null, message: String(s.message ?? "") })) : null;
  else if (type === "attempt_finished" && cur()) {
    Object.assign(cur(), { state: d.passed ? "pass" : "fail", passed: Boolean(d.passed), score: d.score, error: d.error ?? null, message: String(d.message ?? "") });
    r.phase = "between";
  } else if (type === "cancelled") r.status = "cancelled";
  else if (type === "run_finished") {
    r.status = d.solved ? "solved" : r.status === "cancelled" || d.stopped_reason === "cancelled" ? "cancelled" : d.stopped_reason && d.stopped_reason !== "max_attempts" ? "error" : "out";
    r.stopped_reason = d.stopped_reason ?? null;
    r.attempts_used = d.attempts_used ?? r.attempts.length;
    live.stopping = false;
    liveEnd();
    forgetToken();
  }
  notify();
}

async function startLive(csrf, form, key) {
  const res = await fetch("/api/runs", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf, "X-Api-Key": key },
    body: JSON.stringify(form),
  });
  let j = null;
  try { j = await res.json(); } catch { /* fixed text below */ }
  if (!res.ok || !j || !j.run_id) {
    throw new Error(res.status === 429 ? "Another run is active. Wait for it to finish or stop it first."
      : `The server refused the run (${j && typeof j.error === "string" ? j.error : res.status}). Check the task, provider and model, then try again.`);
  }
  attach({ id: j.run_id, task: form.task_id, agent: form.provider, model: form.model, max: form.max_attempts }, csrf, j.cancel_token);
}

// Follow a server-side run: a fresh start, or one found again after a reload (the event buffer replays from the first event).
// The cancel token (not the API key) is kept in sessionStorage so Stop still works after a reload of this tab.
const TOKEN_KEY = "robocoder.live";
function attach(meta, csrf, cancelToken) {
  liveEnd();
  live.run = { ...meta, attempts: [], phase: "writing", status: "running", csrf };
  live.cancelToken = cancelToken;
  live.stopping = false;
  try { if (cancelToken) sessionStorage.setItem(TOKEN_KEY, JSON.stringify({ id: meta.id, token: cancelToken })); } catch { /* storage blocked: Stop is unavailable after a reload */ }
  const es = new EventSource(`/api/runs/${meta.id}/events`);
  live.es = es;
  for (const t of ["run_started", "attempt_started", "agent_done", "eval_done", "attempt_finished", "cancelled", "run_finished"]) {
    es.addEventListener(t, (ev) => { try { onLiveEvent(t, JSON.parse(ev.data)); } catch { /* malformed event: ignored */ } });
  }
  es.onerror = () => { if (live.run && live.run.status === "running" && es.readyState === 2) { live.run.phase = "lost"; notify(); } };
}

async function sessionInfo() {
  try {
    const res = await fetch("/api/session");
    if (!res.ok) return null;
    const j = await res.json();
    return j && typeof j.csrf === "string" ? j : null;
  } catch {
    return null;
  }
}

const forgetToken = () => { try { sessionStorage.removeItem(TOKEN_KEY); } catch { /* ignore */ } };
function savedToken(id) {
  try { const t = JSON.parse(sessionStorage.getItem(TOKEN_KEY) || "null"); return t && t.id === id && typeof t.token === "string" ? t.token : null; } catch { return null; }
}
const hasSavedRun = () => { try { return sessionStorage.getItem(TOKEN_KEY) != null; } catch { return false; } };
let probed = false;
// After a reload the module state is gone: ask the server whether a run is still active and follow it again.
async function reattachActive(ctx) {
  const sess = await sessionInfo();
  const id = sess && typeof sess.active_run_id === "string" && /^[0-9a-f]{48}$/.test(sess.active_run_id) ? sess.active_run_id : null;
  if (!id || live.run) { if (!id) forgetToken(); return; }
  let snap = null;
  try {
    const res = await fetch(`/api/runs/${id}`);
    snap = res.ok ? await res.json() : null;
  } catch { /* the run vanished */ }
  if (!snap || snap.status !== "running" || live.run) { if (!live.run) forgetToken(); return; }
  const token = savedToken(id);
  if (!token) { forgetToken(); return; } // another client's run (or the token is gone): we could not Stop it, so do not pretend to own it
  attach({ id, task: String(snap.task ?? ""), agent: String(snap.provider ?? ""), model: String(snap.model ?? ""), max: Number.isInteger(snap.max_attempts) ? snap.max_attempts : 1 }, sess.csrf, token);
  ctx.rerender();
}

// ---- helpers
function parseHash(hash) {
  const [path, q = ""] = hash.replace(/^#/, "").split("?");
  const params = new URLSearchParams(q);
  const dec = (s) => { try { return decodeURIComponent(s); } catch { return s; } };
  const m = path.match(/^\/run\/(.+)$/);
  if (m) return { name: "run", id: dec(m[1]), params };
  if (path === "/leaderboard") return { name: "leaderboard", params };
  if (path === "/new") return { name: "new", params };
  return { name: "runs", params };
}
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
  const attempts = r.attempts.map((a, i) => ({ ...a, attempt: a.attempt ?? i + 1, state: a.passed ? "pass" : "fail" }));
  const status = r.solved ? "solved" : r.stopped_reason ? "error" : "out";
  return { id: r.run_id, saved: r, task: r.task, agent: r.agent, model: r.model, max: Math.min(max, 12), attempts, status, started: r.started_at || "" };
}
function normLive() {
  const l = live.run;
  if (!l) return null;
  return { id: "live", live: l, task: l.task, agent: l.agent, model: l.model, max: l.max, attempts: l.attempts.map((a) => ({ ...a })), status: l.status, started: "￿" };
}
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

// ---- Run screen
function runScreen(ctx, id, params) {
  const { el, runs, baseUrl, sameOriginUrl } = ctx;
  ctx.setNav("runs");
  const items = runs.map(normSaved).reverse().sort((a, b) => (a.started < b.started ? 1 : a.started > b.started ? -1 : 0));
  const lv = normLive();
  if (lv) items.unshift(lv);
  if (!items.length) {
    ctx.app.replaceChildren(el("section", { class: "card solo", id: "no-runs" }, el("h1", {}, "No runs yet."), el("a", { class: "btn primary", href: "#/new" }, "New run")));
    return;
  }
  const cur = items.find((x) => x.id === id) || (id == null ? items[0] : null);
  if (!cur) {
    ctx.app.replaceChildren(el("section", { class: "card solo" }, el("h1", {}, `No run ${id}`), el("a", { class: "btn", href: "#/" }, "Back to runs")));
    return;
  }
  const mark = (v) => v.status === "running" ? el("span", { class: "mark-run", role: "img", "aria-label": "Running" })
    : v.status === "solved" ? el("span", { class: "mark-ok", role: "img", "aria-label": "Solved" }, "✓") : el("span", { class: "mark-bad", role: "img", "aria-label": "Failed" }, "×");
  const stateText = (v) => v.status === "running" ? `attempt ${Math.max(1, v.attempts.length)} of ${v.max}`
    : v.status === "solved" ? `solved in ${v.saved ? v.saved.attempts_used : v.attempts.length}` : v.status === "error" ? "stopped early" : v.status === "cancelled" ? "stopped" : "failed";
  const list = el("nav", { id: "runlist", "aria-label": "Runs" },
    el("ul", {}, ...items.map((v) => el("li", {}, el("a", { href: runHref(v.id), ...(v === cur ? { "aria-current": "true" } : {}) },
      mark(v), el("span", { class: "task" }, v.task), el("span", { class: "sub" }, `${label(v)}, ${stateText(v)}`))))),
    el("a", { class: "all", href: "#/leaderboard" }, "All runs"));

  // selected attempt
  const attemptNos = cur.attempts.map((a) => a.attempt);
  let sel = posInt(params.get("a"));
  if (sel == null || !attemptNos.includes(sel)) sel = attemptNos.length ? attemptNos[attemptNos.length - 1] : null;
  const at = cur.attempts.find((a) => a.attempt === sel) || null;

  const finished = cur.status !== "running";
  const titleLine = cur.status === "running" ? `${label(cur)} is ${cur.attempts.length >= cur.max ? "on its last attempt" : `on attempt ${Math.max(1, cur.attempts.length)} of ${cur.max}`}.`
    : cur.status === "solved" ? `${label(cur)} solved the task on attempt ${cur.saved ? cur.saved.attempts_used : cur.attempts.length}.`
    : cur.status === "error" ? `${label(cur)} stopped before the task was solved.` : cur.status === "cancelled" ? `${label(cur)} was stopped.` : `${label(cur)} ran out of attempts.`;
  const tile = (n) => {
    const a = cur.attempts.find((x) => x.attempt === n);
    if (!a) return el("li", {}, el("span", { class: "t-idle", role: "img", "aria-label": `Attempt ${n}, not started` }, String(n)));
    const st = a.state === "pass" ? "passed" : a.state === "run" ? "running" : "failed";
    const glyph = a.state === "pass" ? "✓" : a.state === "run" ? "…" : "×";
    const showing = a.attempt === sel;
    return el("li", {}, el("a", { class: `t-${a.state}`, href: runHref(cur.id, n), ...(showing ? { "aria-current": "step" } : {}), "aria-label": `Attempt ${n}, ${st}${showing ? ", showing" : ""}` },
      el("span", { "aria-hidden": "true" }, `${n} ${glyph}`)));
  };
  const strip = el("ol", { id: "strip" }, ...Array.from({ length: cur.max }, (_, i) => tile(i + 1)));

  // result block
  const result = el("div", { id: "result" });
  const seeds = at ? seedList(at) : [];
  const fail = at && at.state === "fail" ? parseFailure(at) : null;
  if (!at) {
    result.append(el("h2", {}, finished ? "No attempts were graded." : "Waiting for the first attempt…"));
  } else if (at.state === "run") {
    result.append(el("h2", {}, `Attempt ${at.attempt} is running`));
  } else {
    const k = seeds.length, p = seeds.filter((s) => s.passed).length;
    const heading = at.state === "pass" ? (k ? `Attempt ${at.attempt} passed all ${k} seeds` : `Attempt ${at.attempt} passed`) : k ? `Attempt ${at.attempt} passed ${p} of ${k} seeds` : `Attempt ${at.attempt} failed`;
    result.append(el("h2", {}, heading));
    if (typeof at.explanation === "string" && at.explanation.trim()) result.append(el("p", { id: "explanation" }, at.explanation));
    const sum = diffStats(at);
    if (sum) result.append(el("p", { class: "mono summary" }, sum));
    if (at.state === "fail") {
      const head = fail.seed != null ? `Seed ${fail.seed} failed${fail.t != null ? ` at ${fail.t} s` : ""}` : seeds.some((s) => !s.passed) ? "A seed failed" : "Held-out seeds failed";
      if (at.error) result.append(el("div", { class: "callout", role: "alert" }, el("strong", {}, "The agent hit an error"), el("code", {}, String(at.error))));
      else result.append(el("div", { class: "callout" }, el("strong", {}, head), el("code", {}, fail.rest || (at.failure_reasons || []).join(", ") || "No details were recorded.")));
    } else if (at.heldout_passed === true) {
      result.append(el("p", { class: "heldout-line" }, Number.isInteger(at.heldout_total) && at.heldout_total > 0 && Number.isFinite(at.heldout_pass_rate)
        ? `Passed ${Math.round(at.heldout_pass_rate * at.heldout_total)} of ${at.heldout_total} held-out seeds` : "Passed held-out seeds"));
    }
  }
  if (cur.status === "error" && cur.saved) {
    const errs = cur.saved.agent_errors || [];
    const e = errs[errs.length - 1];
    const why = ctx.REASON_LABELS[cur.saved.stopped_reason] || cur.saved.stopped_reason;
    result.append(el("div", { class: "callout", id: "agent-error" }, el("strong", {}, `The agent stopped: ${why}. This is not a controller failure.`), el("code", {}, e ? e.message : "No error text was recorded."),
      el("p", {}, el("a", { class: "btn", href: newHref(cur.agent, cur.task) }, "Resume run"))));
  }

  // simulator
  const sim = el("section", { id: "sim", class: "card", "aria-label": "Simulator" });
  const stage = el("div", { id: "stage" });
  const playbtn = el("button", { type: "button", id: "playbtn", "aria-label": "Play", "data-state": "paused" });
  const scrub = el("input", { type: "range", id: "scrub", min: "0", max: "1000", value: "0", step: "1", "aria-label": "Time" });
  const timeread = el("span", { id: "timeread" }, "0.00 of 0 s");
  const seedBox = el("div", { id: "seeds", role: "group", "aria-label": "Seeds" });
  const url = at && at.clip && baseUrl ? sameOriginUrl(at.clip, baseUrl) : null;
  let video = null;
  if (url) {
    video = el("video", { preload: "metadata", src: url.href, muted: "", playsinline: "", "aria-label": "Attempt clip" });
    stage.append(video);
    if (Number.isInteger(at.clip_seed)) stage.append(el("span", { class: "chip" }, `Clip shows seed ${at.clip_seed}`));
  } else {
    const metrics = at ? [dur2(at.agent_seconds) && `agent ${dur2(at.agent_seconds)}`, dur2(at.eval_seconds) && `eval ${dur2(at.eval_seconds)}`, Number.isFinite(at.score) ? `partial credit ${ctx.pct(at.score)}` : null, Number.isFinite(at.cost_usd) ? `$${at.cost_usd.toFixed(2)}` : null].filter(Boolean) : [];
    stage.append(el("div", { class: "empty", id: "no-clip" }, el("p", {}, "No video for this attempt. Rendering needs EGL (", el("code", {}, "MUJOCO_GL=egl"), ")."), metrics.length ? el("p", { class: "metrics" }, metrics.join(" · ")) : null));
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
    b.addEventListener("click", () => { location.hash = runHref(cur.id, sel, s.seed); });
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
  if (cur.status === "out") actions.append(el("a", { class: "btn primary", href: newHref(cur.agent, cur.task) }, "Start a new run"));

  // live block: role=status keeps its node; text is patched on events so assistive tech announces it
  const children = [el("div", {}, el("h1", {}, cur.task), el("p", { class: "line" }, titleLine)), strip, result, actions];
  if (cur.live && cur.status === "running") {
    const phaseText = () => (live.stopping ? "Stopping…" : live.run.phase === "evaluating" ? "Running seeds in the sandbox…" : live.run.phase === "writing" ? "The agent is writing the controller…" : live.run.phase === "lost" ? "Lost the connection to the server." : "Waiting for the next attempt…");
    const stepEl = el("span", { class: "step" }, phaseText());
    const stop = el("button", { type: "button", class: "btn", id: "btn-stop" }, live.stopping ? "Stopping…" : "Stop");
    stop.disabled = live.stopping;
    stop.addEventListener("click", () => {
      live.stopping = true;
      stop.disabled = true;
      stop.textContent = "Stopping…";
      stepEl.textContent = "Stopping…";
      fetch(`/api/runs/${live.run.id}/cancel`, { method: "POST", headers: { "Content-Type": "application/json", "X-CSRF-Token": live.run.csrf, "X-Cancel-Token": live.cancelToken }, body: "{}" })
        .then((r) => { if (!r.ok) throw new Error(String(r.status)); })
        .catch(() => { live.stopping = false; stop.disabled = false; stop.textContent = "Stop"; stepEl.textContent = "Could not stop the run. Try Stop again."; });
    });
    const liveBlock = el("div", { id: "live" }, el("span", { class: "dot", "aria-hidden": "true" }),
      el("div", { class: "txt", role: "status" }, el("strong", {}, `Attempt ${Math.max(1, cur.attempts.length)} is running.`), stepEl), stop);
    children.push(liveBlock);
    const shown = cur.attempts.map((a) => a.state).join();
    const fn = () => {
      if (!liveBlock.isConnected) { live.listeners.delete(fn); return; }
      const l = live.run;
      if (l.status !== "running" || l.attempts.map((a) => a.state).join() !== shown) { live.listeners.delete(fn); ctx.rerender(); return; }
      stepEl.textContent = phaseText();
    };
    live.listeners.add(fn);
  }
  ctx.app.replaceChildren(list, el("section", { id: "runcard", class: "card", "aria-label": "Run" }, ...children), sim);
  // Left and right arrows move between attempts (one handler at a time, removed when another screen renders)
  keyHandler = (e) => {
    if (/^#\/(play|details|leaderboard|new)(\/|\?|$)/.test(location.hash)) return; // screens that return before route() leave this attached
    if (e.altKey || e.ctrlKey || e.metaKey || e.shiftKey || /^(INPUT|SELECT|TEXTAREA)$/.test(e.target.tagName)) return;
    const i = attemptNos.indexOf(sel);
    const next = e.key === "ArrowLeft" ? attemptNos[i - 1] : e.key === "ArrowRight" ? attemptNos[i + 1] : null;
    if (next != null) { e.preventDefault(); location.hash = runHref(cur.id, next); }
  };
  addEventListener("keydown", keyHandler);
}

// ---- Leaderboard screen
function leaderboardScreen(ctx, params) {
  const { el, runs } = ctx;
  ctx.setNav("leaderboard");
  if (!runs.length) {
    ctx.app.replaceChildren(el("section", { class: "card solo", id: "no-results" }, el("h1", {}, "No results yet."), el("a", { class: "btn primary", href: "#/new" }, "Start a run")));
    return;
  }
  const conds = ctx.gate(runs);
  const passing = conds.filter((c) => c.met).length;
  const ranked = passing === conds.length;
  const stats = ctx.agentStats(runs);
  const pooled = (s) => (s.attempted ? s.solved / s.attempted : -1);
  if (ranked) stats.sort((x, y) => (pooled(y) - pooled(x)) || (x.a < y.a ? -1 : 1));
  const selected = stats.find((s) => s.a === params.get("agent")) || stats[0];

  const dl = el("a", { class: "btn", id: "download", href: ctx.dataUrl ? ctx.dataUrl.href : "#", download: "index.json" }, "Download results");
  const blocks = [el("div", { class: "titlerow" }, el("div", {}, el("h1", {}, "Leaderboard"), el("p", { class: "sub" }, "Which agents can write controllers that work, including on seeds they never saw.")), dl)];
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
      el("tbody", {}, ...stats.map(rowEl))))));

  // By task
  const tasks = [...new Set(runs.map((r) => r.task))].sort();
  const plural = (n) => `${n} attempt${n === 1 ? "" : "s"}`;
  const grid = el("table", { id: "bytask" }, el("thead", {}, el("tr", {}, el("th", { class: "agent", scope: "col" }, "Agent"), ...tasks.map((t) => el("th", { scope: "col", title: t }, t)))),
    el("tbody", {}, ...stats.map((s) => el("tr", {}, el("td", { class: "agent", title: s.a }, s.a), ...tasks.map((t) => {
      const rs = s.runs.filter((r) => r.task === t);
      if (!rs.length) return el("td", {}, el("span", { class: "sq s-none", role: "img", "aria-label": `${s.a}, ${t}: not run` }));
      const { run } = ctx.cellInfo(rs);
      const inc = ctx.isIncomplete(run);
      const nm = inc ? `${s.a}, ${t}: incomplete, ${ctx.REASON_LABELS[run.stopped_reason] || run.stopped_reason}` : run.solved ? `${s.a}, ${t}: solved in ${plural(run.attempts_used)}` : `${s.a}, ${t}: failed after ${plural(run.attempts_used)}`;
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
    el("span", { class: "t" }, r.task), el("span", { class: "n" }, plural(r.attempts_used))));
  const per = (v) => (v === "unknown" ? "Not recorded" : v === "no solves" ? "—" : v);
  const side = el("aside", { id: "agentpanel", class: "card", "aria-label": "Selected agent" },
    el("div", {}, el("h2", {}, selected.a), el("p", { class: "adapter" }, adapter)),
    el("div", {}, el("div", { class: "big" }, selected.passRate == null ? "—" : ctx.pct(selected.passRate)), el("p", { class: "ci" }, words)),
    el("dl", {}, el("dt", {}, "Cost per solve"), el("dd", {}, per(selected.costPer)), el("dt", {}, "Tokens per solve"), el("dd", {}, per(selected.tokPer))),
    el("ul", {}, ...mine.map(rowRun)),
    el("a", { class: "btn primary", href: newHref(first.agent) }, `Run ${first.agent} on more tasks`));
  ctx.app.replaceChildren(main, side);
}

// ---- New run
async function newRunScreen(ctx, params, stale) {
  const { el } = ctx;
  ctx.setNav(null);
  const sess = await sessionInfo();
  if (stale()) return; // the user already moved on while the session request was in flight
  if (!sess) {
    ctx.app.replaceChildren(el("section", { class: "card", id: "newrun" }, el("div", { id: "newrun-static" }, el("h1", {}, "Start a run"),
      el("p", { class: "notice" }, "Starting a run needs ", el("code", {}, "robocoder serve"), ". This page is read-only."),
      el("p", { class: "hint" }, "Run ", el("code", {}, "robocoder serve"), " and open this page from there, or look at the read-only preview."),
      el("a", { class: "btn primary", id: "to-playground", href: "#/play" }, "Open the Playground preview"))));
    return;
  }
  const agent = params.get("agent") || "", task = params.get("task") || "";
  const opt = (v, on) => el("option", { value: v, ...(on ? { selected: "" } : {}) }, v);
  const providers = Array.isArray(sess.providers) ? sess.providers.map(String) : [];
  const tasks = Array.isArray(sess.tasks) ? sess.tasks.map(String) : [];
  const err = el("p", { class: "err", role: "alert", hidden: "" });
  const f = {
    task: el("select", { id: "nr-task", name: "task" }, ...tasks.map((t) => opt(t, t === task))),
    provider: el("select", { id: "nr-provider", name: "provider" }, ...providers.map((p) => opt(p, p === agent))),
    model: el("input", { id: "nr-model", name: "model", type: "text", required: "", autocomplete: "off", spellcheck: "false" }),
    attempts: el("input", { id: "nr-attempts", name: "attempts", type: "number", min: "1", max: "8", value: "5" }),
    key: el("input", { id: "nr-key", name: "key", type: "password", required: "", autocomplete: "off" }),
  };
  const submit = el("button", { type: "submit", class: "btn primary", id: "nr-start" }, "Start run");
  const form = el("form", { id: "newrun-form" }, el("h1", {}, "New run"),
    el("label", {}, "Task", f.task), el("label", {}, "Provider", f.provider), el("label", {}, "Model", f.model), el("label", {}, "Attempts", f.attempts),
    el("label", {}, "API key", f.key, el("span", { class: "hint" }, "Kept in this tab only and sent once in a request header. Never saved or shown again.")),
    err, submit);
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    err.hidden = true;
    submit.disabled = true;
    try {
      await startLive(sess.csrf, { task_id: f.task.value, provider: f.provider.value, model: f.model.value, max_attempts: Number(f.attempts.value) }, f.key.value);
      f.key.value = "";
      if (!stale()) location.hash = "#/run/live"; // the user may have navigated away while the POST was in flight
    } catch (ex) {
      err.textContent = ex.message;
      err.hidden = false;
      submit.disabled = false;
    }
  });
  ctx.app.replaceChildren(el("section", { class: "card", id: "newrun" }, form));
}

let keyHandler = null;
let routeSeq = 0;
export function route(hash, ctx) {
  const r = parseHash(hash);
  const seq = ++routeSeq;
  if (!probed) { probed = true; if (hasSavedRun()) reattachActive(ctx); }
  if (keyHandler) { removeEventListener("keydown", keyHandler); keyHandler = null; }
  live.listeners.clear();
  if (r.name === "leaderboard") return leaderboardScreen(ctx, r.params);
  if (r.name === "new") return newRunScreen(ctx, r.params, () => seq !== routeSeq);
  return runScreen(ctx, r.name === "run" ? r.id : null, r.params);
}
