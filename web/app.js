const app = document.getElementById("app");
const params = new URLSearchParams(location.search);
const dataUrl = new URL(params.get("data") || "../results/index.json", location.href);
const baseUrl = new URL(".", dataUrl);

const el = (tag, attrs = {}, ...kids) => {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
  n.append(...kids.filter((k) => k != null));
  return n;
};

const sum = (xs) => xs.reduce((a, b) => a + b, 0);
const mean = (xs) => (xs.length ? sum(xs) / xs.length : null);
const median = (xs) => {
  if (!xs.length) return null;
  const s = [...xs].sort((a, b) => a - b);
  const m = s.length >> 1;
  return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
};
const fmtDur = (s) => {
  if (s == null) return "–";
  return s >= 60 ? `${Math.floor(s / 60)}m${String(Math.round(s % 60)).padStart(2, "0")}s` : `${s.toFixed(1)}s`;
};
const fmtNum = (x, d = 1) => (x == null ? "–" : x.toFixed(d));
const agentKey = (r) => (r.model && r.model !== "default" ? `${r.agent} (${r.model})` : r.agent);

function tokens(run) {
  const a = run.attempts.filter((x) => x.input_tokens != null || x.output_tokens != null);
  return a.length ? sum(a.map((x) => (x.input_tokens || 0) + (x.output_tokens || 0))) : null;
}
function cost(run) {
  const a = run.attempts.filter((x) => x.cost_usd != null);
  return a.length ? sum(a.map((x) => x.cost_usd)) : null;
}

function leaderboard(runs) {
  const agents = [...new Set(runs.map(agentKey))].sort();
  const tasks = [...new Set(runs.map((r) => r.task))].sort();
  const rows = agents.map((a) => {
    const rs = runs.filter((r) => agentKey(r) === a);
    const solvedRuns = rs.filter((r) => r.solved);
    const tok = rs.map(tokens).filter((x) => x != null);
    const cst = rs.map(cost).filter((x) => x != null);
    return {
      a,
      passRate: solvedRuns.length / rs.length,
      solvedTasks: new Set(solvedRuns.map((r) => r.task)).size,
      attemptedTasks: new Set(rs.map((r) => r.task)).size,
      meanAtt: mean(solvedRuns.map((r) => r.attempts_used)),
      medWall: median(rs.map((r) => r.total_wall_seconds)),
      tok: tok.length ? sum(tok) : null,
      cst: cst.length ? sum(cst) : null,
    };
  });
  const hasTok = rows.some((r) => r.tok != null);
  const hasCost = rows.some((r) => r.cst != null);
  const head = ["Agent", "Pass rate", "Tasks solved", "Mean attempts", "Median wall", ...(hasTok ? ["Tokens"] : []), ...(hasCost ? ["Cost"] : [])];
  const t1 = el("table", { id: "leaderboard" },
    el("thead", {}, el("tr", {}, ...head.map((h, i) => el("th", i ? { class: "num" } : {}, h)))),
    el("tbody", {}, ...rows.map((r) => el("tr", {},
      el("td", {}, r.a),
      el("td", { class: "num" }, `${(r.passRate * 100).toFixed(0)}%`),
      el("td", { class: "num" }, `${r.solvedTasks}/${r.attemptedTasks}`),
      el("td", { class: "num" }, fmtNum(r.meanAtt)),
      el("td", { class: "num" }, fmtDur(r.medWall)),
      hasTok ? el("td", { class: "num" }, r.tok == null ? "–" : r.tok.toLocaleString("en-US")) : null,
      hasCost ? el("td", { class: "num" }, r.cst == null ? "–" : `$${r.cst.toFixed(2)}`) : null,
    ))));
  const t2 = el("table", { id: "matrix" },
    el("thead", {}, el("tr", {}, el("th", {}, "Agent"), ...tasks.map((t) => el("th", {}, t)))),
    el("tbody", {}, ...agents.map((a) => el("tr", {}, el("td", {}, a), ...tasks.map((t) => {
      const rs = runs.filter((r) => agentKey(r) === a && r.task === t);
      if (!rs.length) return el("td", { class: "muted" }, "–");
      return el("td", {}, ...rs.map((r) => el("div", {},
        el("a", { href: `#/run/${encodeURIComponent(r.run_id)}`, class: `num ${r.solved ? "ok" : "fail"}` },
          `${r.solved ? "✓" : "✗"} ${r.attempts_used} att, ${fmtDur(r.total_wall_seconds)}`))));
    })))));
  return [el("h2", {}, "Leaderboard"), t1, el("h2", {}, "Per task"), t2];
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

function runView(runs, id) {
  const run = runs.find((r) => r.run_id === id);
  if (!run) return [el("p", { class: "error" }, `No run ${id}`)];
  const detail = el("div", { id: "detail" });
  const list = el("ul", { class: "attempts" });
  const buttons = [];
  const show = (at) => {
    buttons.forEach((b, i) => b.setAttribute("aria-pressed", String(run.attempts[i] === at)));
    const reasons = at.failure_reasons || [];
    detail.replaceChildren(
      at.clip ? el("video", { controls: "", src: new URL(at.clip, baseUrl).href }) : el("p", { class: "muted" }, "No clip"),
      el("h2", {}, at.passed ? "Passed" : "Failed"),
      el("p", { id: "failure" },
        el("span", { class: "num" }, reasons.join(", ") || (at.passed ? "" : "unknown")),
        at.message ? el("span", {}, ` ${at.message}`) : null),
      el("h2", {}, "Diff vs previous attempt"),
      at.diff_from_previous ? diffView(at.diff_from_previous) : el("p", { class: "muted", id: "diff" }, "No previous attempt."),
      el("h2", {}, "Controller"),
      el("pre", { id: "code" }, at.controller_code || ""),
    );
  };
  run.attempts.forEach((at) => {
    const b = el("button", { "data-attempt": at.attempt, "aria-pressed": "false" },
      el("span", { class: `num ${at.passed ? "ok" : "fail"}` }, `${at.passed ? "✓" : "✗"} Attempt ${at.attempt}`),
      el("br"),
      el("span", { class: "muted num" }, `${fmtDur(at.agent_seconds)} agent · ${fmtDur(at.eval_seconds)} eval`));
    b.addEventListener("click", () => show(at));
    buttons.push(b);
    list.append(el("li", {}, b));
  });
  if (run.attempts.length) show(run.attempts[0]);
  return [
    el("p", {}, el("a", { href: "#/" }, "← Leaderboard")),
    el("h2", {}, `${agentKey(run)} on ${run.task}`),
    el("p", { class: "muted num" }, `${run.solved ? "solved" : "not solved"} · ${run.attempts_used} attempts · ${fmtDur(run.total_wall_seconds)}`),
    el("div", { class: "viewer" }, list, detail),
  ];
}

async function main() {
  let runs;
  try {
    const res = await fetch(dataUrl);
    if (!res.ok) throw new Error(`${res.status} ${dataUrl.pathname}`);
    runs = await res.json();
  } catch (e) {
    app.replaceChildren(el("p", { class: "error" }, `Could not load results: ${e.message}`));
    return;
  }
  if (runs.some((r) => r.fixture)) {
    document.getElementById("source").replaceChildren(el("span", { class: "fixture" }, "fixture data"));
  }
  const render = () => {
    const m = location.hash.match(/^#\/run\/(.+)$/);
    app.replaceChildren(...(m ? runView(runs, decodeURIComponent(m[1])) : leaderboard(runs)));
  };
  addEventListener("hashchange", render);
  render();
}
main();
