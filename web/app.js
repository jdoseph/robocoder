const app = document.getElementById("app");
const asArr = (v) => (Array.isArray(v) ? v : []);
const params = new URLSearchParams(location.search);

// Only same-origin relative URLs are ever fetched or embedded.
function sameOriginUrl(raw, base) {
  try {
    if (typeof raw !== "string" || !raw || raw.includes("\\") || raw.startsWith("//") || /^[a-z][a-z0-9+.-]*:/i.test(raw)) return null;
    const u = new URL(raw, base);
    return u.origin === location.origin ? u : null;
  } catch {
    return null;
  }
}
const dataUrl = sameOriginUrl(params.get("data") || "../results/index.json", location.href);
const baseUrl = dataUrl ? new URL(".", dataUrl) : null;

const el = (tag, attrs = {}, ...kids) => {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
  n.append(...kids.filter((k) => k != null)); // strings become text nodes: never parsed as HTML
  return n;
};

let taskLabel = (id) => id; // "name (id)" of a named custom task, once pages/session.js is in

// The small SVG foreman (docs/MASCOT.md), decorative: the text beside it says the same. Null until mascot.js is in, and el() skips null.
let mascot = null;
const figure = (expr, chest, size) => mascot?.foreman({ expr, chest, size, label: false }) ?? null;
const errorView = (id, text) => el("section", { class: "card solo", id }, figure("confused", "fail", 120), el("p", { class: "error" }, text));

const sum = (xs) => xs.reduce((a, b) => a + b, 0);
const mean = (xs) => (xs.length ? sum(xs) / xs.length : null);
const median = (xs) => {
  if (!xs.length) return null;
  const s = [...xs].sort((a, b) => a - b);
  const m = s.length >> 1;
  return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
};
// Mirrors leaderboard.fmt_duration: round first, then split into minutes and seconds.
const fmtDur = (x) => {
  if (x == null || !Number.isFinite(x)) return "-";
  const s = Math.round(x);
  return s >= 60 ? `${Math.floor(s / 60)}m${String(s % 60).padStart(2, "0")}s` : `${s}s`;
};
const fmtNum = (x, d = 1) => (x == null ? "-" : x.toFixed(d));
// Mirrors leaderboard.fmt_pct: snap float noise to 6 decimals, then round half up (issue #6).
const pct = (x) => `${Number((x * 100).toFixed(6)).toFixed(0)}%`;
// Mirrors leaderboard._snap_half_up: snap to 6 decimals, then round half up on the decimal digits (x finite, 0 <= x < 1e15).
const snapHalfUp = (x, places) => {
  const [i, f] = (x + 0).toFixed(6).split(".");
  let n = BigInt(i + f.slice(0, places));
  if (f[places] >= "5") n += 1n;
  const d = n.toString().padStart(places + 1, "0");
  return places ? d.slice(0, -places) + "." + d.slice(-places) : d;
};
const validNum = (x) => typeof x === "number" && Number.isFinite(x) && x >= 0;
// Mirrors leaderboard.per_solve: 'unknown' unless every record is known, 'no solves' at zero successes.
function perSolve(atts, successes) {
  let costKnown = atts.length > 0 && atts.every((x) => validNum(x.cost_usd));
  let tokKnown = atts.length > 0 && atts.every((x) =>
    (x.input_tokens != null || x.output_tokens != null) &&
    (x.input_tokens == null || validNum(x.input_tokens)) && (x.output_tokens == null || validNum(x.output_tokens)));
  const costTotal = costKnown ? sum(atts.map((x) => x.cost_usd)) : 0;
  if (costKnown && !(Number.isFinite(costTotal) && costTotal < 1e15)) costKnown = false;
  const total = tokKnown ? sum(atts.map((x) => (x.input_tokens || 0) + (x.output_tokens || 0))) : 0;
  if (tokKnown && !(Number.isFinite(total) && total <= Number.MAX_SAFE_INTEGER)) tokKnown = false;
  const cost = costKnown && successes ? "$" + snapHalfUp(costTotal / successes, 2) : costKnown ? "no solves" : "unknown";
  let tokens = tokKnown ? "no solves" : "unknown";
  if (tokKnown && successes) {
    let q, rem;
    if (Number.isInteger(total)) {
      const S = BigInt(successes);  // exact integer arithmetic (total is a safe integer)
      q = BigInt(total) / S;
      rem = Number(BigInt(total) % S);
      q = Number(q);
    } else {
      q = Math.floor(total / successes);
      rem = total % successes;
    }
    tokens = (q + (rem * 2 >= successes ? 1 : 0)).toLocaleString("en-US");
  }
  return { cost, tokens };
}
const agentKey = (r) => (r.model && r.model !== "default" ? `${r.agent} (${r.model})` : r.agent);
const cmp = (a, b) => (a < b ? -1 : a > b ? 1 : 0);
const isIncomplete = (r) => Boolean(r.stopped_reason) && !r.solved;
const wallKey = (r) => (r.total_wall_seconds != null && Number.isFinite(r.total_wall_seconds) ? r.total_wall_seconds : Infinity);
const bestRun = (rs) => [...rs].sort((a, b) =>
  (!a.solved - !b.solved) || (isIncomplete(a) - isIncomplete(b)) || (a.attempts_used - b.attempts_used) ||
  (wallKey(a) - wallKey(b)) || cmp(a.run_id, b.run_id))[0];
const REASON_LABELS = Object.assign(Object.create(null), { agent_limit: "usage limit", agent_error: "agent crash" });
const INCOMPLETE_NOTE = "Incomplete runs (agent crash or usage limit) are excluded from pass rate; they are not controller failures. Tokens and cost include them.";
const ORDER_NOTE = "Agents are ordered by pass rate with at least 5 trials expected on every task: trials that are missing (incomplete or never run) count as not solved in the order, not in the pass rate shown.";
const RANKING_RULE = "Rank order: solved / jobs. Every agent has at least 5 jobs on each task that one of our agents has an eligible trial on; trials that are missing (not run, incomplete or excluded) count as not solved.";
const yesNo = (v) => (v == null ? "–" : v ? "✓ pass" : "✗ fail");

function cellInfo(rs) {
  const complete = rs.filter((r) => !isIncomplete(r));
  if (!complete.length) {
    const b = bestRun(rs);
    return { run: b, cls: "warn", text: `⚠ incomplete: ${REASON_LABELS[b.stopped_reason] || b.stopped_reason}` };
  }
  const n = complete.length;
  const k = complete.filter((r) => r.solved).length;
  const b = bestRun(complete);
  if (n === 1) {
    return b.solved
      ? { run: b, cls: "ok", text: `✓ ${b.attempts_used} att, ${fmtDur(b.total_wall_seconds)}` }
      : { run: b, cls: "fail", text: `✗ ${b.attempts_used} att` };
  }
  if (k === n) {
    return { run: b, cls: "ok", text: `✓ ${k}/${n} (${b.attempts_used} att, ${fmtDur(b.total_wall_seconds)})` };
  }
  if (k === 0) {
    return { run: b, cls: "fail", text: `✗ 0/${n} (${b.attempts_used} att)` };
  }
  return { run: b, cls: "", text: `${k}/${n} (${pct(k / n)}, best ${b.attempts_used} att, ${fmtDur(b.total_wall_seconds)})` };
}

// Mirrors robocoder/stats.py (pass@1, pass^k, Wilson 95% interval). Endpoints are pinned like Python.
const WILSON_Z = 1.96;
function wilson(c, n) {
  const p = c / n;
  const denom = 1 + (WILSON_Z * WILSON_Z) / n;
  const center = (p + (WILSON_Z * WILSON_Z) / (2 * n)) / denom;
  const half = (WILSON_Z * Math.sqrt((p * (1 - p)) / n + (WILSON_Z * WILSON_Z) / (4 * n * n))) / denom;
  return [c === 0 ? 0 : Math.max(0, center - half), c === n ? 1 : Math.min(1, center + half)];
}
// C(c,k) / C(n,k) as a running product; exactly 0 when c < k.
function passHatK(n, c, k) {
  if (n === 0 || k > n) return null;
  if (c < k) return 0;
  let v = 1;
  for (let i = 0; i < k; i++) v *= (c - i) / (n - i);
  return v;
}

function trialsView(runs) {
  const groups = new Map();
  for (const r of runs) {
    if (isIncomplete(r)) continue;
    const key = JSON.stringify([agentKey(r), r.task]);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(r);
  }
  const k = Math.max(0, ...[...groups.values()].map((g) => g.length));
  const rows = [...groups.entries()]
    .map(([key, g]) => [...JSON.parse(key), g])
    .sort((x, y) => cmp(x[0], y[0]) || cmp(x[1], y[1]))
    .map(([a, t, g]) => {
      const n = g.length;
      const c = g.filter((r) => r.solved).length;
      const [lo, hi] = wilson(c, n);
      const hat = passHatK(n, c, k);
      return el("tr", {},
        el("td", {}, a), el("td", {}, taskLabel(t)),
        el("td", { class: "num" }, String(n)),
        el("td", { class: "num" }, `${pct(c / n)} [${pct(lo)}, ${pct(hi)}]`),
        el("td", { class: "num" }, hat == null ? "-" : pct(hat)));
    });
  if (!rows.length) return [];
  const head = ["Agent", "Task", "Trials", "pass@1 (95% CI)", "pass^k"];
  return [
    el("h2", {}, "Trials"),
    el("table", { id: "trials" },
      el("thead", {}, el("tr", {}, ...head.map((h, i) => el("th", i > 1 ? { class: "num" } : {}, h)))),
      el("tbody", {}, ...rows)),
    el("p", { id: "trials-note", class: "muted" },
      `k = ${k} (the most trials in any group); pass^k is the chance all k trials solve the task, '-' when a group has fewer than k trials. CI is the Wilson 95% interval.`),
  ];
}

// Scoring-integrity gate. Mirrors robocoder/integrity.py (conditions, is_publishable) and the ranking in
// robocoder/leaderboard.py (ranking_table). Keep ids, rules and formulas in sync.
const MIN_TRIALS = 5;
let gateStatus = null; // {audit_ok, audit_detail, verify_ok, verify_detail} from gate.json next to the data file; null when absent
const isLeakFlagged = (r) => Boolean(r.leak_audit && r.leak_audit.status === "flagged");
const isWebFlagged = (r) => Boolean(r.web_audit && r.web_audit.status === "flagged");
const isPublishable = (r) => r.heldout_mode === "salted" && provenanceComplete(r) && !isLeakFlagged(r) && !isWebFlagged(r);
const rowMode = (r) => (r.heldout_mode !== "salted" ? "public-dev" : isLeakFlagged(r) ? "leak-flagged" : isWebFlagged(r) ? "web-flagged" : isPublishable(r) ? "eligible" : "legacy");
const provenanceComplete = (r) => Boolean(r.provenance && r.chain && Object.keys(r.chain).length && r.provenance.model_source !== "unresolved" && r.provenance.cli_version && r.provenance.max_attempts != null && r.provenance.harness_dirty === false && /^[0-9a-f]{40}$/.test(String(r.provenance.harness_git_sha ?? "")));

function gate(runs) {
  const out = [];
  const audit = gateStatus ? gateStatus.audit_ok : null;
  out.push({ id: "audit", label: "Every grader audit passes (robocoder audit)", met: audit === true,
    detail: audit == null ? "audit status unknown: not run" : (gateStatus.audit_detail || (audit ? "all audit controllers behave as expected" : "an audit controller mismatched")) });
  const notSalted = runs.filter((r) => r.heldout_mode !== "salted").length;
  out.push({ id: "salted", label: "Only salted held-out seeds are used", met: runs.length > 0 && notSalted === 0,
    detail: !runs.length ? "no results yet" : notSalted ? `${notSalted} of ${runs.length} results used public-dev seeds` : "all results used salted seeds" });
  const pairs = new Map();
  for (const r of runs) {
    if (isIncomplete(r)) continue;
    const key = JSON.stringify([agentKey(r), r.task]);
    pairs.set(key, (pairs.get(key) || 0) + (isPublishable(r) ? 1 : 0));
  }
  const short = [...pairs.values()].filter((n) => n < MIN_TRIALS).length;
  out.push({ id: "trials", label: `Every agent x task pair has k>=${MIN_TRIALS} trials`, met: pairs.size > 0 && short === 0,
    detail: !pairs.size ? "no results yet" : short ? `${short} of ${pairs.size} agent x task pairs have fewer than ${MIN_TRIALS} ranking-eligible trials` : `all ${pairs.size} pairs have k>=${MIN_TRIALS}` });
  const missing = runs.filter((r) => !provenanceComplete(r)).length;
  out.push({ id: "provenance", label: "Every row records model, CLI version, budget and a hash-chained replay", met: runs.length > 0 && missing === 0,
    detail: !runs.length ? "no results yet" : missing ? `${missing} of ${runs.length} rows lack provenance or a hash chain` : "all rows have provenance and a chain" });
  out.push({ id: "cpu_limits", label: "Step limits are CPU-time based", met: true, detail: "shipped in 29daac4" });
  const verified = gateStatus && gateStatus.verify_ok != null ? gateStatus.verify_ok : null; // written by `robocoder leaderboard`, which runs verify
  out.push({ id: "verify", label: "robocoder verify reproduces every published row on a clean checkout", met: verified === true,
    detail: verified == null ? "verify not run (leaderboard --skip-verify)" : (gateStatus.verify_detail || (verified ? "every published row verified" : "a published row failed verify")) });
  return out;
}

// Mirrors robocoder/stats.py mean_ci: normal-approximation 95% interval of the mean (sample sd), clamped to [0, 1].
function meanCi(xs) {
  if (xs.length < 2) return null;
  const n = xs.length;
  const m = sum(xs) / n;
  const sd = Math.sqrt(sum(xs.map((x) => (x - m) ** 2)) / (n - 1));
  const half = (WILSON_Z * sd) / Math.sqrt(n);
  return [m, Math.max(0, m - half), Math.min(1, m + half)];
}

function gateView(runs) {
  const conds = gate(runs);
  const bad = conds.filter((c) => !c.met);
  if (!bad.length) return [];
  return [el("div", { id: "preview-banner", class: "preview-banner", role: "note" },
    el("strong", {}, "PREVIEW: this leaderboard is not final. Unmet conditions:"),
    el("ul", {}, ...conds.map((c) => el("li", { class: c.met ? "met" : "unmet", "data-cond": c.id },
      `${c.met ? "met" : "UNMET"}: ${c.label}`, c.met ? "" : ` (${c.detail})`))))];
}

// The rows of the ranking table, best first (mirrors leaderboard.ranking_table). The Workbench rank uses them too.
function rankingEntries(runs) {
  const byAgent = new Map();
  for (const r of runs) {
    if (isIncomplete(r) || !isPublishable(r)) continue;
    const a = agentKey(r);
    if (!byAgent.has(a)) byAgent.set(a, new Map());
    const bt = byAgent.get(a);
    if (!bt.has(r.task)) bt.set(r.task, []);
    bt.get(r.task).push(r);
  }
  const boardTasks = [...new Set([...byAgent.values()].flatMap((bt) => [...bt.keys()]))];
  return [...byAgent.entries()].map(([a, bt]) => {
    const rs = [...bt.values()].flat();
    const n = rs.length;
    const c = rs.filter((r) => r.solved).length;
    const jobs = sum(boardTasks.map((t) => Math.max((bt.get(t) || []).length, MIN_TRIALS))); // missing trials count as not solved
    const [lo, hi] = wilson(c, n);
    const scores = rs.map((r) => r.score).filter((x) => typeof x === "number" && Number.isFinite(x));
    const ci = meanCi(scores);
    const mn = Math.min(...[...bt.values()].map((t) => t.length));
    return { a, tasks: bt.size, mn, n, c, jobs, rate: c / n, lo, hi, scoreMean: scores.length ? sum(scores) / scores.length : -1,
      scoreTxt: !scores.length ? "-" : ci ? `${pct(ci[0])} [${pct(ci[1])}, ${pct(ci[2])}]` : `${pct(scores[0])} (n=1)` };
  }).sort((x, y) => (y.c / y.jobs - x.c / x.jobs) || (y.scoreMean - x.scoreMean) || cmp(x.a, y.a));
}

function rankingView(runs) {
  const entries = rankingEntries(runs);
  const pd = runs.filter((r) => rowMode(r) === "public-dev").length;
  const legacy = runs.filter((r) => rowMode(r) === "legacy").length;
  const leaked = runs.filter((r) => rowMode(r) === "leak-flagged").length;
  const web = runs.filter((r) => rowMode(r) === "web-flagged").length;
  const note = el("p", { id: "ranking-note", class: "muted" },
    `${RANKING_RULE} ${pd} public-dev and ${legacy} legacy (salted, no provenance or chain) results are listed in the tables below but excluded from the ranking.${leaked ? ` ${leaked} leak-flagged result(s) (the agent read or mentioned answer files) are excluded from the ranking too.` : ""}${web ? ` ${web} web-flagged result(s) (the agent used a web tool in a round without web) are excluded from the ranking too.` : ""} Pass rate: pooled solved / complete trials with the Wilson 95% interval; mean score: normal-approximation 95% interval.`);
  if (!entries.length) {
    return [el("h2", {}, "Ranking (eligible results only)"),
      el("p", { id: "ranking-empty" }, figure("sleepy", "idle", 28), "No ranking-eligible results yet (needs salted held-out seeds, provenance and a hash chain)."), note];
  }
  const head = ["Rank", "Agent", "Tasks", "Min trials / task", "Completed / jobs", "Solved / jobs (rank order)", "Pass rate of completed (95% CI)", "Mean score (95% CI)", "Status"];
  return [el("h2", {}, "Ranking (eligible results only)"),
    el("table", { id: "ranking" },
      el("thead", {}, el("tr", {}, ...head.map((h) => el("th", {}, h)))),
      el("tbody", {}, ...entries.map((e, i) => el("tr", {},
        el("td", { class: "num" }, String(i + 1)), el("td", {}, e.a), el("td", { class: "num" }, String(e.tasks)), el("td", { class: "num" }, String(e.mn)),
        el("td", { class: "num completed-jobs" }, `${e.n} / ${e.jobs}`), el("td", { class: "num solved-jobs" }, `${e.c} / ${e.jobs} (${pct(e.c / e.jobs)})`),
        el("td", { class: "num ci" }, `${pct(e.rate)} [${pct(e.lo)}, ${pct(e.hi)}]`), el("td", { class: "num score-ci" }, e.scoreTxt),
        el("td", { class: e.mn >= MIN_TRIALS ? "ranked" : "preview-status" }, e.mn >= MIN_TRIALS ? "ranked" : `preview: insufficient trials (<${MIN_TRIALS})`))))),
    note];
}

// Per-agent numbers shared by the legacy tables and the Workbench Leaderboard (mirrors robocoder/leaderboard.py).
function agentStats(runs) {
  const agents = [...new Set(runs.map(agentKey))].sort();
  const tasks = [...new Set(runs.map((r) => r.task))].sort();
  const rows = agents.map((a) => {
    const rs = runs.filter((r) => agentKey(r) === a);
    const completeByTask = tasks
      .map((t) => rs.filter((r) => r.task === t && !isIncomplete(r)))
      .filter((x) => x.length);
    const allComplete = completeByTask.flat();
    const allSolved = allComplete.filter((r) => r.solved);
    const taskRates = completeByTask.map((ts) => ts.filter((r) => r.solved).length / ts.length);
    const atts = rs.flatMap((r) => [...r.attempts, ...(r.agent_errors || [])]);
    const tok = atts.filter((x) => x.input_tokens != null || x.output_tokens != null).map((x) => (x.input_tokens || 0) + (x.output_tokens || 0));
    const cst = atts.filter((x) => x.cost_usd != null && Number.isFinite(x.cost_usd)).map((x) => x.cost_usd);
    const per = perSolve(atts, allSolved.length);
    const walls = allComplete.map((r) => r.total_wall_seconds).filter((x) => x != null && Number.isFinite(x));
    const taskHo = completeByTask
      .map((ts) => ts.map((r) => r.heldout_pass_rate).filter((x) => x != null && Number.isFinite(x)))
      .filter((xs) => xs.length)
      .map(mean);
    const taskScores = completeByTask
      .map((ts) => ts.map((r) => r.score).filter((x) => typeof x === "number" && Number.isFinite(x)))
      .filter((xs) => xs.length)
      .map(mean);
    return {
      a,
      // mirrors the order in leaderboard.py tables(): missing trials count as not solved
      order: taskRates.length ? Number((sum(completeByTask.map((ts) => ts.filter((r) => r.solved).length / Math.max(ts.length, MIN_TRIALS))) / tasks.length).toFixed(9)) : -1,
      passRate: taskRates.length ? mean(taskRates) : null,
      solved: allSolved.length,
      attempted: allComplete.length,
      runs: rs,
      incomplete: rs.filter(isIncomplete).length,
      agentErrors: sum(rs.map((r) => (r.agent_errors || []).length)),
      meanAtt: mean(allSolved.map((r) => r.attempts_used)),
      medWall: median(walls),
      tok: tok.length ? sum(tok) : null,
      cst: cst.length ? sum(cst) : null,
      costPer: per.cost,
      tokPer: per.tokens,
      ho: taskHo.length ? mean(taskHo) : null,
      score: taskScores.length ? mean(taskScores) : null,
      leak: (() => {
        const audited = rs.filter((r) => r.leak_audit);
        return audited.length ? `${audited.filter((r) => r.leak_audit.status === "flagged").length} / ${audited.length}` : "-";
      })(),
    };
  }).sort((x, y) => (y.order - x.order) || ((y.passRate ?? -1) - (x.passRate ?? -1)) || cmp(x.a, y.a));
  return rows;
}

function leaderboard(runs) {
  const agents = [...new Set(runs.map(agentKey))].sort();
  const tasks = [...new Set(runs.map((r) => r.task))].sort();
  const rows = agentStats(runs);
  const head = ["Agent", "Trials solved", "Incomplete", "Agent errors", "Pass rate", "Mean attempts", "Median wall", "Tokens", "Cost", "Cost / solve", "Tokens / solve", "Held-out", "Partial credit", "Leak flags"];
  const t1 = el("table", { id: "leaderboard" },
    el("thead", {}, el("tr", {}, ...head.map((h, i) => el("th", i ? { class: "num" } : {}, h)))),
    el("tbody", {}, ...rows.map((r) => el("tr", {},
      el("td", {}, r.a),
      el("td", { class: "num" }, `${r.solved} / ${r.attempted}`),
      el("td", { class: "num incomplete-count" }, String(r.incomplete)),
      el("td", { class: "num agent-error-count" }, String(r.agentErrors)),
      el("td", { class: "num" }, r.passRate == null ? "-" : pct(r.passRate)),
      el("td", { class: "num" }, fmtNum(r.meanAtt)),
      el("td", { class: "num" }, fmtDur(r.medWall)),
      el("td", { class: "num" }, r.tok == null ? "-" : r.tok.toLocaleString("en-US")),
      el("td", { class: "num" }, r.cst == null || !(Math.abs(r.cst) < 1e15) ? "-" : `$${r.cst.toFixed(2)}`),
      el("td", { class: "num" }, r.costPer),
      el("td", { class: "num" }, r.tokPer),
      el("td", { class: "num heldout" }, r.ho == null ? "-" : pct(r.ho)),
      el("td", { class: "num partial-credit" }, r.score == null ? "-" : pct(r.score)),
      el("td", { class: r.leak.startsWith("0 ") || r.leak === "-" ? "num leak-flags" : "num leak-flags leak-flagged" }, r.leak),
    ))));
  const note = el("p", { id: "incomplete-note", class: "muted" }, `${INCOMPLETE_NOTE} ${ORDER_NOTE}`);
  const t2 = el("table", { id: "matrix" },
    el("thead", {}, el("tr", {}, el("th", {}, "Agent"), ...tasks.map((t) => el("th", {}, taskLabel(t))))),
    el("tbody", {}, ...agents.map((a) => el("tr", {}, el("td", {}, a), ...tasks.map((t) => {
      const rs = runs.filter((r) => agentKey(r) === a && r.task === t);
      if (!rs.length) return el("td", { class: "muted" }, "-");
      const { run: r, cls, text } = cellInfo(rs);
      return el("td", {}, el("a", { href: `#/details/run/${encodeURIComponent(r.run_id)}`, class: cls ? `num ${cls}` : "num" }, text));
    })))));
  return [...gateView(runs), ...rankingView(runs), el("h2", {}, "Leaderboard"), t1, note, el("h2", {}, "Per task"), t2, ...trialsView(runs)];
}

function diffView(text) {
  const pre = el("pre", { class: "diff", id: "diff" });
  for (const line of text.split("\n")) {
    let cls = "";
    if (line.startsWith("+++") || line.startsWith("---") || line.startsWith("@@")) cls = "hunk";
    else if (line.startsWith("+")) cls = "add";
    else if (line.startsWith("-")) cls = "del";
    pre.append(el("span", cls ? { class: cls } : {}, line || " "));
  }
  return pre;
}

// Label describes the clipped seed, not the attempt: clipSeedPassed false -> failed, true -> passed (plus a
// held-out note when the attempt itself failed only on held-out seeds). Old runs lack clip_seed_passed: no verdict.
function clipEl(clip, clipSeed, clipSeedPassed, heldoutPassed) {
  const u = baseUrl && sameOriginUrl(clip, baseUrl);
  if (!u) return el("p", { class: "muted" }, "No clip");
  const video = el("video", { controls: "", preload: "metadata", src: u.href });
  if (!Number.isInteger(clipSeed)) return video;
  const verdict = clipSeedPassed === false ? " (failed)"
    : clipSeedPassed === true ? (heldoutPassed === false ? " (passed; failed on held-out seeds)" : " (passed)") : "";
  const label = el("p", { class: "muted clip-seed" }, `clip: seed ${clipSeed}${verdict}`);
  return el("div", {}, video, label);
}

// Mirrors episode.safety_line / safety.aggregate_safety: clamp share of steps plus any typed trip code.
function safetyEl(s) {
  if (!s) return null;
  const parts = [`${Number(s.clamp_pct ?? 0).toFixed(1)}% of steps clamped`];
  if (s.trip_reasons.length) parts.push(`tripped: ${s.trip_reasons.join(", ")}`);
  return el("p", { id: "safety", class: s.trip_reasons.length ? "num fail" : "num muted" }, `Safety envelope: ${parts.join(" · ")}`);
}

// Replay badge from AttemptRecord.replay (robocoder/replay.py summarize()); absent when never checked.
function replayEl(r) {
  if (!r || typeof r !== "object") return null;
  const map = {
    verified: ["replay verified", "replay-ok"],
    diverged: ["diverged", "replay-bad"],
    task_changed: ["task changed", "replay-na"],
    no_replay_data: ["no replay data", "replay-na"],
  };
  const [label, cls] = map[r.status] || ["no replay data", "replay-na"];
  const extra = r.status === "verified" && r.mode ? ` (${r.mode})`
    : r.status === "diverged" && r.first_divergent_step != null ? ` at step ${r.first_divergent_step}` : "";
  return el("p", { id: "replay-badge", class: `num replay-badge ${cls}`, "data-status": String(r.status) }, `${label}${extra}`);
}

// Anti-cheat badge from AttemptRecord.anti_cheat (robocoder/anticheat.py); absent when never checked.
function antiCheatEl(ac) {
  if (!ac || typeof ac !== "object") return null;
  const map = {
    clean: ["anti-cheat: clean", "ac-clean"],
    suspicious: ["anti-cheat: suspicious", "ac-suspicious"],
    cheat: ["anti-cheat: cheat", "ac-cheat"],
  };
  const known = typeof ac.status === "string" && Object.prototype.hasOwnProperty.call(map, ac.status);
  const [label, cls] = known ? map[ac.status] : ["anti-cheat: unknown", "ac-unknown"];
  const kids = [el("p", { id: "anticheat-badge", class: `num ac-badge ${cls}`, "data-status": String(ac.status) }, label)];
  if (ac.status !== "clean" && Array.isArray(ac.findings) && ac.findings.length) {
    kids.push(el("ul", { id: "anticheat-findings", class: "ac-findings num" }, ...ac.findings.map((f) => {
      const loc = f.line != null ? `line ${f.line} · ` : "";
      const src = f.source ? ` [${f.source}]` : "";
      return el("li", {}, `${loc}${f.code || "finding"}${src}: ${f.message || ""}`);
    })));
  }
  return el("div", { id: "anticheat", "data-status": String(ac.status) }, ...kids);
}

// Leak audit from AttemptRecord.leak_audit (robocoder/leakaudit.py); absent on runs that predate it.
function leakAuditEl(la) {
  if (!la || typeof la !== "object") return null;
  const flagged = la.status === "flagged";
  const known = flagged || la.status === "clean";
  const label = flagged ? "leak audit: flagged" : known ? "leak audit: clean" : "leak audit: unknown";
  const cls = flagged ? "leak-flagged" : known ? "leak-clean" : "leak-unknown";
  const kids = [el("p", { id: "leak-badge", class: `num leak-badge ${cls}`, "data-status": String(la.status) }, label)];
  if (flagged && Array.isArray(la.findings) && la.findings.length) {
    kids.push(el("ul", { id: "leak-findings", class: "leak-findings num" }, ...la.findings.map((f) =>
      el("li", {}, `${f.source || "?"}${f.line != null ? `:${f.line}` : ""} · ${f.category || "finding"} (${f.access || "mention"}): ${f.evidence || ""}`))));
  }
  return el("div", { id: "leak-audit", "data-status": String(la.status) }, ...kids);
}

// Domain randomization recorded for the held-out seeds (robocoder/randomize.py); absent on older runs and unrandomized tasks.
const PHYSICS_COLS = [
  ["body_mass_scale", "mass ×"], ["geom_friction_scale", "friction ×"], ["joint_damping_scale", "damping ×"],
  ["actuator_gain_scale", "gain ×"], ["sensor_noise_q_std", "q noise σ"], ["sensor_noise_qd_std", "qd noise σ"], ["latency_steps", "latency (steps)"],
];
function physicsEl(rows) {
  if (!Array.isArray(rows)) return null;
  const valid = rows.filter((r) => r && typeof r === "object" && !Array.isArray(r));
  if (!valid.length) return null;
  const fmt = (v) => (typeof v !== "number" || !Number.isFinite(v) ? "-" : Number.isInteger(v) ? String(v) : String(Number(v.toPrecision(3))));
  const table = el("table", { class: "num" },
    el("thead", {}, el("tr", {}, el("th", {}, "#"), ...PHYSICS_COLS.map(([, label]) => el("th", {}, label)))),
    el("tbody", {}, ...valid.map((r, i) => el("tr", {}, el("td", {}, String(i + 1)), ...PHYSICS_COLS.map(([k]) => el("td", {}, fmt(r[k])))))));
  return el("details", { id: "heldout-physics" },
    el("summary", {}, `Held-out physics: ${valid.length} seeds randomized`),
    el("p", { class: "muted" }, "Sampled per held-out seed from the task's randomize.toml; visible seeds run nominal physics."),
    table);
}

// Reason codes plus the one-sentence message.
function failureP(at) {
  return el("p", { id: "failure" },
    el("span", { class: "num" }, at.failure_reasons.join(", ") || (at.passed ? "" : "unknown")),
    at.message ? el("span", {}, ` ${at.message}`) : null);
}

// ---- Replay bundle hash chain, verified in the browser (mirrors robocoder/chain.py: genesis, attempt_hash, controller and
// replay-file sha256). Not re-checked here: result_sha256 (needs Python float repr) and bundle internals; `robocoder verify` does both.
const CHAIN_VERSION = 1;
const sha256Hex = async (data) => {
  const buf = await crypto.subtle.digest("SHA-256", typeof data === "string" ? new TextEncoder().encode(data) : data);
  return [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("");
};
const isHex64 = (s) => typeof s === "string" && /^[0-9a-f]{64}$/.test(s);

async function gunzipJson(buf) {
  const stream = new Blob([buf]).stream().pipeThrough(new DecompressionStream("gzip"));
  return JSON.parse(await new Response(stream).text());
}

// -> {status: "none"|"verified"|"unverified"|"broken", problems: string[], bundles: {[attempt]: bundle|null}}
const isObjLike = (x) => x && typeof x === "object" && !Array.isArray(x);
const REPLAY_FILE_RE = /^replays\/[0-9A-Za-z_-]+\/attempt_[0-9]+\.json\.gz$/; // chain.bundle_relpath: nothing else is ever fetched

async function verifyChain(run, base) {
  const chain = run.chain;
  const out = { status: "none", problems: [], bundles: {} };
  if (chain == null || (isObjLike(chain) && !Object.keys(chain).length)) return out;
  const bad = (m) => out.problems.push(m);
  try {
    const attempts = chain.attempts;
    if (!isObjLike(chain)) {
      bad("unsupported or malformed chain");
    } else if (!Array.isArray(attempts) || chain.version !== CHAIN_VERSION || !attempts.every((e) => e && typeof e === "object")) {
      bad("unsupported or malformed chain");
    } else if (!attempts.length) {
      bad("chain covers no attempts");
    } else {
      // a regrade keeps the genesis bound to the task hash the row was first graded under (mirrors chain.origin_task_hash)
      const first = Array.isArray(run.regrades) && run.regrades.length ? run.regrades[0] : null;
      const originHash = first && isObjLike(first.previous) ? first.previous.task_hash : run.task_hash;
      const genesis = await sha256Hex(`robocoder-chain-v${CHAIN_VERSION}|${run.run_id}|${originHash ?? ""}`);
      if (chain.genesis !== genesis) bad("genesis does not match run id / task hash");
      if (!attempts.every((e, i) => e.attempt === i + 1)) bad("chain attempts are not numbered 1..n in order");
      if (attempts.length !== run.attempts.length) bad(`chain has ${attempts.length} attempts but the result has ${run.attempts.length}`);
      let prev = genesis;
      let unavailable = 0;
      for (let i = 0; i < attempts.length; i++) {
        const e = attempts[i];
        const tag = `attempt ${e.attempt}`;
        const fields = [e.controller_sha256, e.report_sha256, e.replay_sha256];
        if (!fields.every(isHex64) || !(e.heldout_report_sha256 === null || isHex64(e.heldout_report_sha256))) {
          bad(`${tag}: missing or malformed hash field`);
          break;
        }
        const expect = await sha256Hex(JSON.stringify([prev, e.attempt, e.controller_sha256, e.report_sha256, e.heldout_report_sha256, e.replay_sha256]));
        if (e.prev !== prev) bad(`${tag}: prev does not link to the previous attempt`);
        if (e.hash !== expect) bad(`${tag}: hash does not match its fields`);
        prev = typeof e.hash === "string" ? e.hash : expect;
        const at = run.attempts[i];
        if (at && at.attempt != null && at.attempt !== e.attempt) bad(`${tag}: result attempt ${at.attempt} does not match chain attempt ${e.attempt}`);
        if (at && (await sha256Hex(at.controller_code)) !== e.controller_sha256) bad(`${tag}: controller code does not match controller_sha256`);
        const u = base && typeof e.replay_file === "string" && REPLAY_FILE_RE.test(e.replay_file) ? sameOriginUrl(e.replay_file, base) : null;
        if (!u || !u.pathname.startsWith(base.pathname)) { bad(`${tag}: replay file path invalid`); continue; }
        let buf = null;
        try {
          const res = await fetch(u);
          if (res.ok) buf = await res.arrayBuffer();
        } catch { /* unreachable: counted below */ }
        if (!buf) { unavailable++; out.bundles[i + 1] = null; continue; }
        if ((await sha256Hex(buf)) !== e.replay_sha256) { bad(`${tag}: replay file sha256 mismatch (file was modified)`); out.bundles[i + 1] = { tampered: true }; continue; }
        try {
          const b = await gunzipJson(buf);
          if (!b || b.run_id !== run.run_id || b.attempt !== e.attempt) bad(`${tag}: bundle belongs to a different run or attempt`);
          else if (typeof b.controller !== "string" || (await sha256Hex(b.controller)) !== e.controller_sha256) bad(`${tag}: bundle controller does not match controller_sha256`);
          else out.bundles[i + 1] = b;
        } catch { bad(`${tag}: bundle unreadable`); out.bundles[i + 1] = { tampered: true }; }
      }
      if (chain.head !== prev) bad("chain head does not equal the last attempt hash");
      out.unavailable = unavailable;
    }
  } catch (err) {
    bad(`chain could not be verified: ${err && err.message ? err.message : err}`);
  }
  out.status = out.problems.length ? "broken" : out.unavailable ? "unverified" : "verified";
  return out;
}

function chainEl(v) {
  if (!v || v.status === "none") return null;
  const label = {
    verified: "chain verified (hashes recomputed in browser, replay bundles checked)",
    unverified: `chain links consistent, ${v.unavailable} replay bundle(s) unavailable: not verified`,
    broken: "chain broken",
  }[v.status];
  const cls = { verified: "chain-ok", unverified: "chain-na", broken: "chain-bad" }[v.status];
  return el("div", { id: "chain" },
    el("p", { id: "chain-badge", class: `num chain-badge ${cls}`, "data-status": v.status }, label),
    v.problems.length ? el("ul", { id: "chain-problems", class: "chain-problems" }, ...v.problems.map((p) => el("li", {}, p))) : null);
}

// SeedResult.diagnostics (robocoder/diagnostics.py) as stored in the bundle's report; every field is optional.
const dnum = (v) => (typeof v === "number" && Number.isFinite(v) ? String(Number(v.toPrecision(4))) : "-");
const isObj = (x) => x && typeof x === "object" && !Array.isArray(x);
function diagnosticsEl(bundle) {
  const seeds = bundle && bundle.report && Array.isArray(bundle.report.seeds) ? bundle.report.seeds.filter((s) => isObj(s) && isObj(s.diagnostics)) : [];
  if (!seeds.length) return null;
  const sorted = [...seeds].sort((a, b) => Number(a.passed === true) - Number(b.passed === true));
  const block = (s) => {
    const d = s.diagnostics;
    const ff = isObj(d.first_failure) ? d.first_failure : null;
    const rows = Object.entries({ ...(isObj(d.signals) ? d.signals : {}), ...(isObj(d.actions) ? d.actions : {}) }).filter(([, x]) => isObj(x));
    const clip = isObj(d.clipping) ? Object.entries(d.clipping).filter(([, c]) => isObj(c)) : [];
    const range = Array.isArray(d.action_range) ? ` (limits ${dnum(d.action_range[0])} to ${dnum(d.action_range[1])})` : "";
    return el("details", { class: "diag-seed", ...(s === sorted[0] ? { open: "" } : {}) },
      el("summary", {}, `Seed ${String(s.seed)}: ${s.passed ? "passed" : "failed"}`),
      ff ? el("p", { class: "num fail" }, `First failure: step ${String(ff.step)}, t=${Number(ff.t).toFixed(2)} s, ${String(ff.reason ?? "failed")}. State then: ${
        Object.entries(isObj(ff.state) ? ff.state : {}).map(([k, v]) => `${k}=${dnum(v)}`).join(", ")}`) : el("p", { class: "num muted" }, "No failure on this seed."),
      rows.length ? el("table", { class: "diag-signals" },
        el("thead", {}, el("tr", {}, ...["Signal", "min", "max", "final"].map((h) => el("th", {}, h)))),
        el("tbody", {}, ...rows.map(([k, x]) => el("tr", {}, el("td", { class: "num" }, k), el("td", { class: "num" }, dnum(x.min)), el("td", { class: "num" }, dnum(x.max)), el("td", { class: "num" }, dnum(x.final)))))) : null,
      clip.length ? el("p", { class: "num muted" }, `Actuator clipping${range}: ${clip.map(([k, c]) => `${k} ${dnum(Number(c.fraction) * 100)}% (${String(c.at_limit)}/${String(c.steps)})`).join(", ")}`) : null);
  };
  return el("div", { id: "diagnostics" }, el("h2", {}, "Diagnostics (visible seeds)"), ...sorted.map(block));
}

function runView(runs, id) {
  const run = runs.find((r) => r.run_id === id);
  if (!run) return [figure("confused", "fail", 120), el("p", { class: "error" }, `No run ${id}`), el("p", {}, el("a", { href: "#/details" }, "← Leaderboard"))];
  const detail = el("div", { id: "detail" });
  const chainBox = el("div", { id: "chain-box" });
  const verification = verifyChain(run, baseUrl);
  let current = null;
  const diagSlot = el("div", { id: "diag-slot" });
  const showDiag = async (at) => {
    const v = await verification;
    if (current !== at) return;
    const b = v.bundles[run.attempts.indexOf(at) + 1]; // by position, as verifyChain pairs them
    if (b && b.tampered) diagSlot.replaceChildren(el("p", { id: "diagnostics-note", class: "muted" }, "Diagnostics not shown: this attempt's replay bundle failed its sha256 check."));
    else diagSlot.replaceChildren(...(b ? [diagnosticsEl(b)] : []).filter((n) => n != null));
  };
  verification.then((v) => chainBox.replaceChildren(...[chainEl(v)].filter((n) => n != null)), () => {});
  const list = el("ul", { class: "attempts" });
  const buttons = [];
  const show = (at) => {
    buttons.forEach((b, i) => b.setAttribute("aria-pressed", String(run.attempts[i] === at)));
    current = at;
    diagSlot.replaceChildren();
    showDiag(at);
    const reasons = at.failure_reasons;
    const phys = physicsEl(at.heldout_randomization);
    detail.replaceChildren(
      clipEl(at.clip, at.clip_seed, at.clip_seed_passed, at.heldout_passed),
      el("h2", {}, at.passed ? "Passed" : "Failed"),
      failureP(at),
      ...(at.safety ? [safetyEl(at.safety)] : []),
      ...(at.replay ? [replayEl(at.replay)] : []),
      ...(at.anti_cheat ? [antiCheatEl(at.anti_cheat)] : []),
      ...(at.leak_audit ? [leakAuditEl(at.leak_audit)] : []),
      diagSlot,
      el("p", { id: "heldout", class: "num" }, `Held-out: ${yesNo(at.heldout_passed)}`,
        at.heldout_pass_rate != null ? ` (${pct(at.heldout_pass_rate)})` : null),
      ...(phys ? [phys] : []),
      ...(typeof at.score === "number" && Number.isFinite(at.score)
        ? [el("p", { id: "partial-credit", class: "num muted" }, `Partial credit: ${pct(at.score)}`)]
        : []),
      el("h2", {}, "Diff vs previous attempt"),
      at.diff_from_previous ? diffView(at.diff_from_previous) : el("p", { class: "muted", id: "diff" }, "No previous attempt."),
      el("h2", {}, "Controller"),
      el("pre", { id: "code" }, at.controller_code),
    );
  };
  run.attempts.forEach((at, i) => {
    const n = at.attempt ?? i + 1;
    const attScore = typeof at.score === "number" && Number.isFinite(at.score) ? ` · ${pct(at.score)}` : "";
    const b = el("button", { "data-attempt": String(n), "aria-pressed": "false" },
      el("span", { class: `num ${at.passed ? "ok" : "fail"}` }, `${at.passed ? "✓" : "✗"} Attempt ${n}`),
      el("br"),
      el("span", { class: "muted num" }, `${fmtDur(at.agent_seconds)} agent · ${fmtDur(at.eval_seconds)} eval${attScore}`));
    b.addEventListener("click", () => show(at));
    buttons.push(b);
    list.append(el("li", {}, b));
  });
  if (run.attempts.length) show(run.attempts[0]);
  const errs = run.agent_errors || [];
  const reasonLabel = REASON_LABELS[run.stopped_reason] || run.stopped_reason;
  const banner = isIncomplete(run)
    ? el("p", { class: "incomplete-banner" }, `⚠ Run incomplete (${reasonLabel}) — excluded from pass rate, not a controller failure`)
    : null;
  const errSection = errs.length
    ? el("div", { class: "agent-errors" },
      el("h2", {}, `Agent errors (${errs.length})`),
      el("table", {},
        el("thead", {}, el("tr", {}, ...["Before attempt", "Reason", "Agent time", "Message"].map((h) => el("th", {}, h)))),
        el("tbody", {}, ...errs.map((e) => el("tr", {},
          el("td", { class: "num" }, String(e.attempt)), el("td", { class: "num" }, e.reason),
          el("td", { class: "num" }, fmtDur(e.agent_seconds)), el("td", {}, e.message))))))
    : null;
  const noAttempts = run.attempts.length ? null : el("p", { class: "muted no-attempts" }, "No controller attempts were graded in this run");
  const statusText = run.solved ? "solved" : isIncomplete(run) ? `incomplete (${run.stopped_reason})` : "not solved";
  const errCount = (run.agent_errors || []).length;
  const errSuffix = errCount ? ` · ${errCount} agent error${errCount === 1 ? "" : "s"}` : "";
  const regradeNodes = [];
  if (run.regrades.length) {
    const rg = run.regrades[run.regrades.length - 1];
    const date = typeof rg.regraded_at === "string" && rg.regraded_at.length >= 10 ? rg.regraded_at.slice(0, 10) : "?";
    const newVer = rg.new.task_version != null ? ` under task v${rg.new.task_version}` : "";
    const newStatus = (rg.new.solved ?? run.solved) ? "solved" : "not solved";
    const reasons = rg.failure_reasons.length ? ` (${rg.failure_reasons.join(", ")})` : "";
    const prevStatus = rg.previous.solved ? "solved" : "not solved";
    const prevVer = rg.previous.task_version != null ? `task v${rg.previous.task_version}` : "an unrecorded task version";
    regradeNodes.push(
      el("p", { class: "muted regrade" },
        `regraded ${date}${newVer}: ${newStatus}${reasons} · was ${prevStatus} under ${prevVer}`),
    );
  }
  const exportBox = el("div", { id: "export-box" });
  import("./pages/export.js").then((m) => m.mountExport(exportBox, run), () => {}); // lazy, like routes.js
  const scoreSuffix = typeof run.score === "number" && Number.isFinite(run.score) ? ` · partial credit ${pct(run.score)}` : "";
  return [
    el("p", {}, el("a", { href: "#/details" }, "← Leaderboard")),
    el("h2", {}, `${agentKey(run)} on ${taskLabel(run.task)}`),
    el("p", { class: "muted num" },
      `${statusText} · ${run.attempts_used} attempt${run.attempts_used === 1 ? "" : "s"}${errSuffix} · ${fmtDur(run.total_wall_seconds)} · held-out ${yesNo(run.heldout_passed)}${scoreSuffix}`),
    ...(run.leak_audit && run.leak_audit.status === "flagged"
      ? [el("p", { id: "leak-run-flag", class: "num leak-flagged" },
        `leak flagged in attempt${asArr(run.leak_audit.flagged_attempts).length === 1 ? "" : "s"} ${asArr(run.leak_audit.flagged_attempts).join(", ") || "-"}: ${asArr(run.leak_audit.categories).join(", ")}${asArr(run.leak_audit.flagged_agent_errors).length ? ` (also agent error call${asArr(run.leak_audit.flagged_agent_errors).length === 1 ? "" : "s"} ${asArr(run.leak_audit.flagged_agent_errors).join(", ")})` : ""}`)]
      : []),
    ...(isWebFlagged(run) ? [el("p", { id: "web-run-flag", class: "num leak-flagged" },
      `web tool used in a round without web: ${Object.entries(run.web_audit.calls || {}).map(([t, n]) => `${t} x${n}`).join(", ")}`)] : []),
    ...(run.provenance && run.provenance.web ? [el("p", { id: "run-rules", class: "muted num" },
      `Rules of this run: ${run.provenance.timeout_s != null ? `${run.provenance.timeout_s} s per agent call, ` : ""}no web`)] : []),
    banner,
    chainBox,
    ...regradeNodes,
    exportBox,
    errSection,
    noAttempts,
    ...(run.attempts.length ? [el("div", { class: "viewer" }, list, detail)] : []),
  ];
}

const unit = (v) => (typeof v === "number" && Number.isFinite(v) ? Math.min(1, Math.max(0, v)) : null);

let dupes = 0;

function clean(data) {
  if (!Array.isArray(data)) throw new Error("index is not a list");
  const seen = new Set();
  return data.filter((r) => r && typeof r === "object").filter((r) => {
    const id = String(r.run_id ?? "");
    if (!id) return true;
    if (seen.has(id)) { dupes++; return false; }  // first entry wins, as in robocoder/leaderboard.py
    seen.add(id);
    return true;
  }).filter((r) => r && typeof r === "object").map((r) => ({
    ...r,
    run_id: String(r.run_id ?? ""),
    agent: String(r.agent ?? "?"),
    task: String(r.task ?? "?"),
    attempts_used: Number(r.attempts_used) || 0,
    total_wall_seconds: Number(r.total_wall_seconds) || 0,
    stopped_reason: r.stopped_reason ? String(r.stopped_reason) : null,
    score: unit(r.score),
    leak_audit: r.leak_audit && typeof r.leak_audit === "object" && !Array.isArray(r.leak_audit) ? r.leak_audit : null,
    agent_errors: (Array.isArray(r.agent_errors) ? r.agent_errors : []).filter((x) => x && typeof x === "object" && !Array.isArray(x)).map((x) => ({
      ...x,
      attempt: Number.isFinite(Number(x.attempt)) && x.attempt != null ? Number(x.attempt) : 0,
      reason: String(x.reason ?? "unknown"),
      message: String(x.message ?? ""),
      agent_seconds: Number.isFinite(Number(x.agent_seconds)) && x.agent_seconds != null ? Number(x.agent_seconds) : 0,
    })),
    regrades: (Array.isArray(r.regrades) ? r.regrades : [])
      .filter((x) => x && typeof x === "object" && !Array.isArray(x))
      .map((x) => ({
        ...x,
        previous: x.previous && typeof x.previous === "object" && !Array.isArray(x.previous) ? x.previous : {},
        new: x.new && typeof x.new === "object" && !Array.isArray(x.new) ? x.new : {},
        failure_reasons: Array.isArray(x.failure_reasons) ? x.failure_reasons.map(String) : [],
      })),
    attempts: (Array.isArray(r.attempts) ? r.attempts : []).filter((x) => x && typeof x === "object").map((x) => ({
      ...x,
      failure_reasons: Array.isArray(x.failure_reasons) ? x.failure_reasons.map(String) : [],
      controller_code: String(x.controller_code ?? ""),
      diff_from_previous: String(x.diff_from_previous ?? ""),
      score: unit(x.score),
      replay: x.replay && typeof x.replay === "object" && !Array.isArray(x.replay) ? x.replay : null,
      anti_cheat: x.anti_cheat && typeof x.anti_cheat === "object" && !Array.isArray(x.anti_cheat)
        ? { ...x.anti_cheat, findings: Array.isArray(x.anti_cheat.findings) ? x.anti_cheat.findings.filter((f) => f && typeof f === "object") : [] }
        : null,
      leak_audit: x.leak_audit && typeof x.leak_audit === "object" && !Array.isArray(x.leak_audit)
        ? { ...x.leak_audit, findings: Array.isArray(x.leak_audit.findings) ? x.leak_audit.findings.filter((f) => f && typeof f === "object") : [] }
        : null,
      safety: x.safety && typeof x.safety === "object" && !Array.isArray(x.safety)
        ? { ...x.safety, trip_reasons: Array.isArray(x.safety.trip_reasons) ? x.safety.trip_reasons.map(String) : [] }
        : null,
      heldout_randomization: Array.isArray(x.heldout_randomization)
        ? (() => {
          const rows = x.heldout_randomization.filter((p) => p && typeof p === "object" && !Array.isArray(p));
          return rows.length ? rows : null;
        })()
        : null,
    })),
  }));
}

async function main() {
  let runs, res;
  let from = document.body; // what had focus when the first navigation started: a link, if one is opened while the results load
  const early = () => { from = document.activeElement; };
  addEventListener("hashchange", early);
  const mascotIn = import("./mascot.js").then((m) => {
    mascot = m;
    document.getElementById("loading")?.prepend(figure("focused", "running", 120)); // the first render replaces #loading
  }).catch(() => {}); // pages that do not need it still work
  const mascotReady = Promise.race([mascotIn, new Promise((r) => setTimeout(r, 1000))]); // nor do they wait for it for long
  try {
    if (!dataUrl) throw new Error("data must be a same-origin relative path");
    res = await fetch(dataUrl);
    if (res.status === 404 && !params.get("data")) { // a fresh install has no results file yet: no runs, not an error
      runs = [];
      document.getElementById("source").textContent = "no results/index.json";
    } else {
      if (!res.ok) throw new Error(`${res.status} ${dataUrl.pathname}`);
      runs = clean(await res.json());
    }
  } catch (e) {
    await mascotReady;
    app.replaceChildren(errorView("load-error", `Could not load results: ${e.message}`));
    return;
  }
  try {
    const g = await fetch(new URL("gate.json", baseUrl));
    if (g.ok) { const j = await g.json(); if (j && typeof j === "object") gateStatus = j; }
  } catch { /* no gate.json: the audit condition is shown as unknown (unmet) */ }
  if (runs.some((r) => r.fixture)) {
    document.getElementById("source").replaceChildren(el("span", { class: "fixture" }, "fixture data"));
  }
  if (dupes) {
    document.getElementById("source").append(el("span", { id: "dup-note", class: "muted" }, `${dupes} duplicate run(s) ignored`));
  }
  let gen = 0;
  let lastPath = null;
  let wbMod = null;
  let navEntries = [
    { id: "nav-runs", nav: "runs" },
    { id: "nav-leaderboard", nav: "leaderboard" },
    { id: "nav-tasks", nav: "tasks" },
  ];
  // Lazy import: keeps app.js free of static imports (tests evaluate its source directly).
  const routesReady = import("./pages/routes.js");
  const setNav = (name) => {
    const seen = new Set();
    for (const item of navEntries) {
      seen.add(item.id);
      const a = document.getElementById(item.id);
      if (a) { if (item.nav === name) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current"); }
    }
    for (const a of document.querySelectorAll('nav[aria-label="Main"] a')) {
      if (a.id && seen.has(a.id)) continue;
      const key = a.dataset.nav;
      if (key && key === name) a.setAttribute("aria-current", "page");
      else a.removeAttribute("aria-current");
    }
  };
  // Chrome matches :focus-visible on a scripted focus at page load, so the heading ring follows the last real input instead.
  let keyboard = false;
  addEventListener("keydown", () => { keyboard = true; }, true);
  addEventListener("pointerdown", () => { keyboard = false; }, true);
  // from: what had focus when the navigation started. If the user has moved the focus since, it stays there.
  const focusH1 = (from) => {
    const h1 = app.querySelector("h1");
    if (!h1) return;
    const at = document.activeElement;
    if (at && ![document.body, from, h1].includes(at)) return;
    if (!h1.hasAttribute("tabindex")) h1.setAttribute("tabindex", "-1");
    h1.classList.toggle("kbd-focus", keyboard);
    h1.focus();
  };
  const doc = (nodes) => app.replaceChildren(el("div", { class: "doc" }, ...nodes.filter((n) => n != null)));
  // Runs drawer. On a phone it covers the page (style.css, same 700px), so the page behind it is inert until it closes.
  const drawerToggle = document.getElementById("drawer-toggle");
  const phone = matchMedia("(max-width: 700px)");
  const setDrawer = (open) => {
    const list = document.getElementById("runlist");
    list?.classList.toggle("open", open);
    drawerToggle?.setAttribute("aria-expanded", String(open));
    const covers = open && phone.matches;
    for (const n of [...document.getElementById("top").children, ...app.children]) n.inert = covers && n !== drawerToggle && n !== list;
    if (!covers) return;
    scrollTo(0, 0); // keeps the Run list button, which closes the drawer, above it
    if (!list.contains(document.activeElement)) drawerToggle.focus();
  };
  const drawerOpen = () => Boolean(document.getElementById("runlist")?.classList.contains("open"));
  const render = async (moveFocus = true, from = document.activeElement) => {
    const my = ++gen;
    if (moveFocus) setDrawer(false); // a redraw of the same page leaves it as it is (#148)
    try {
      const routes = await routesReady;
      await mascotReady;
      if (my !== gen) return;
      navEntries = routes.NAV_ENTRIES;
      const parsed = routes.parseHash(location.hash);
      document.title = parsed.title;
      setNav(parsed.entry ? parsed.entry.nav : null);
      const shouldFocus = moveFocus && (lastPath === null || parsed.path !== lastPath);
      const session = await import("./pages/session.js");
      if (my !== gen) return;
      taskLabel = session.taskLabel;
      if (parsed.path !== lastPath && ["details", "runs", "run", "leaderboard"].includes(parsed.name)) await session.loadTaskNames(runs.map((r) => r.task), res);
      if (my !== gen) return;
      if (parsed.name === "details") {
        wbMod?.leave?.();
        doc(parsed.id != null ? runView(runs, parsed.id) : [el("p", {}, el("a", { href: "#/leaderboard" }, "← Leaderboard")), ...leaderboard(runs)]);
        lastPath = parsed.path;
        if (shouldFocus) focusH1(from);
        return;
      }
      wbMod = await import("./workbench.js");
      if (my !== gen) return;
      await wbMod.route(location.hash, { runs, el, figure, sameOriginUrl, dataUrl, baseUrl, agentKey, isIncomplete, bestRun, cellInfo, gate, wilson, pct, fmtDur, fmtNum, agentStats, rankingEntries, ORDER_NOTE, RANKING_RULE, diffView, REASON_LABELS, app, setNav, isStale: () => my !== gen, rerender: () => render(false) });
      if (my !== gen) return;
      lastPath = parsed.path;
      if (shouldFocus) focusH1(from);
    } catch (e) {
      if (my === gen) {
        lastPath = null;
        app.replaceChildren(errorView("render-error", `Could not render: ${e.message}`));
      }
    } finally {
      if (my === gen) setDrawer(drawerOpen()); // the page behind an open drawer is new, or the drawer is gone
    }
  };
  drawerToggle?.addEventListener("click", () => { if (document.getElementById("runlist")) setDrawer(!drawerOpen()); });
  phone.addEventListener("change", () => setDrawer(drawerOpen()));
  document.addEventListener("keydown", (e) => {
    if (!phone.matches || !drawerOpen()) return;
    if (e.key === "Escape") { setDrawer(false); drawerToggle.focus(); }
    else if (e.key === "ArrowLeft" || e.key === "ArrowRight") e.stopPropagation(); // they switch attempts on the page behind
    else if (e.key === "Tab") { // Tab goes round the Run list button and the drawer
      const last = document.querySelector("#runlist a.all");
      const [from, to] = e.shiftKey ? [drawerToggle, last] : [last, drawerToggle];
      if (document.activeElement === from) { e.preventDefault(); to.focus(); }
    }
  });
  removeEventListener("hashchange", early);
  addEventListener("hashchange", () => render(true));
  render(true, from);
}
main();
