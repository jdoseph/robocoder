// Playground slice 1 (E0): read-only shell at #/play. No execution, no server writes.
// Rendering helpers come from app.js so the diff, clip and failure code is shared with the run viewer.

// One-line goals, copied from each task's TaskSpec.goal in robocoder/tasks/*/task.py.
export const TEMPLATES = [
  ["acrobot_swingup", "Swing a two-link pendulum with a motor only at the elbow from hanging at rest up above a height line and hold it there."],
  ["arm_reach", "Move a 2-link arm's end effector onto a target point and hold it still."],
  ["biped_balance", "Keep a planar biped standing for 8 s while it is pushed twice."],
  ["block_push", "Push a sliding block across a table onto a goal location with a planar pusher."],
  ["block_push_wall", "Push a sliding block through a gap in a wall onto a goal on the far side with a planar pusher."],
  ["cartpole_balance", "Balance a pole upright on a moving cart for 10 s."],
  ["cartpole_swingup", "Swing a hanging pole up by pumping the cart on a short rail, then balance it upright for the final 3 s of a 14 s episode."],
  ["pick_place", "Pick up a box with a gantry gripper, carry it over a wall and set it down on a target pad."],
  ["so101_pick_place", "Pick up a cube with an SO-101 arm's gripper and place it in a goal zone, then release it (LeRobot joint interface)."],
  ["so101_reach", "Move an SO-101 arm's gripper tip onto a 3-D target point and hold it still (LeRobot joint interface)."],
  ["so101_stack", "Pick up the red cube with an SO-101 arm's gripper and stack it stably on top of the free blue cube, then release it (LeRobot joint interface)."],
];

export function parsePlayHash(hash) {
  const m = hash.match(/^#\/play(?:\/([^/]+)(?:\/(\d+))?)?\/?$/);
  if (!m) return null;
  let id = null;
  if (m[1]) { try { id = decodeURIComponent(m[1]); } catch { id = m[1]; } }
  return { id, attempt: m[2] ? Number(m[2]) : null };
}

export function playView(runs, deps, route) {
  const { el, diffView, clipEl, failureP, fmtDur, agentKey, pct } = deps;
  const state = { task: null, run: null, at: null };
  const runById = (id) => runs.find((r) => r.run_id === id) || null;
  if (route.id != null) {
    state.run = runById(route.id);
    state.task = state.run ? state.run.task : null;
    if (state.run) {
      const i = state.run.attempts.findIndex((a, k) => (a.attempt ?? k + 1) === route.attempt);
      state.at = i >= 0 ? i : 0;
    }
  }

  const templates = el("ul", { id: "templates", class: "templates" });
  const select = el("select", { id: "run-select", "aria-label": "Saved run" });
  const goalPane = el("section", { id: "pane-goal", class: "pane" }, el("h2", {}, "1 · Goal / templates"));
  const replayPane = el("section", { id: "pane-replay", class: "pane" }, el("h2", {}, "2 · Replay"));
  const codePane = el("section", { id: "pane-code", class: "pane" }, el("h2", {}, "3 · Code diff + why it failed"));

  const syncHash = () => {
    if (state.run && state.at != null && state.run.attempts[state.at]) history.replaceState(null, "", `#/play/${encodeURIComponent(state.run.run_id)}/${state.run.attempts[state.at].attempt ?? state.at + 1}`);
    else if (state.run) history.replaceState(null, "", `#/play/${encodeURIComponent(state.run.run_id)}`);
    else history.replaceState(null, "", "#/play");
  };

  const fillSelect = () => {
    const rs = runs.filter((r) => state.task == null || r.task === state.task);
    select.replaceChildren(el("option", { value: "" }, "Pick a saved run…"),
      ...rs.map((r) => el("option", { value: r.run_id }, `${agentKey(r)} on ${r.task} · ${r.solved ? "solved" : "not solved"} · ${r.attempts_used} att`)));
    select.value = state.run && rs.includes(state.run) ? state.run.run_id : "";
  };

  const renderTemplates = () => {
    templates.replaceChildren(...TEMPLATES.map(([task, goal]) => {
      const n = runs.filter((r) => r.task === task).length;
      const b = el("button", { type: "button", "aria-pressed": String(state.task === task) }, el("span", { class: "num" }, task));
      b.addEventListener("click", () => {
        state.task = state.task === task ? null : task;
        if (state.run && state.task && state.run.task !== state.task) { state.run = null; state.at = null; route = { id: null, attempt: null }; }
        renderAll();
      });
      return el("li", { "data-task": task }, b, el("span", { class: "goal" }, goal), el("span", { class: "muted count" }, `${n} saved run${n === 1 ? "" : "s"}`));
    }));
  };

  const renderReplay = () => {
    const kids = [el("h2", {}, "2 · Replay")];
    if (route.id != null && !state.run) kids.push(el("p", { class: "muted" }, `No saved run "${route.id}" in this data.`));
    else if (state.run) {
      const run = state.run;
      kids.push(el("p", { class: "muted num" }, `${agentKey(run)} on ${run.task} · ${run.solved ? "solved" : "not solved"} · ${fmtDur(run.total_wall_seconds)}`));
      if (!run.attempts.length) kids.push(el("p", { class: "muted" }, "No controller attempts were graded in this run."));
      else {
        const list = el("div", { id: "play-attempts", role: "group", "aria-label": "Attempts" });
        const btns = run.attempts.map((a, i) => {
          const n = a.attempt ?? i + 1;
          const b = el("button", { type: "button", "data-attempt": String(n), "aria-pressed": String(i === state.at) },
            el("span", { class: `num ${a.passed ? "ok" : "fail"}` }, `${a.passed ? "✓" : "✗"} Attempt ${n}`),
            typeof a.score === "number" ? el("span", { class: "muted num" }, ` · ${pct(a.score)}`) : null);
          b.addEventListener("click", () => pick(i));
          b.addEventListener("keydown", (e) => {
            const d = e.key === "ArrowLeft" ? -1 : e.key === "ArrowRight" ? 1 : 0;
            if (!d) return;
            const j = i + d;
            if (j < 0 || j >= btns.length) return;
            e.preventDefault();
            pick(j, true);
          });
          return b;
        });
        list.append(...btns);
        kids.push(list, clipEl(run.attempts[state.at].clip, run.attempts[state.at].clip_seed, run.attempts[state.at].clip_seed_passed, run.attempts[state.at].heldout_passed));
      }
    } else if (state.task) {
      const n = runs.filter((r) => r.task === state.task).length;
      kids.push(el("p", { class: "muted" }, n ? `${n} saved run${n === 1 ? "" : "s"} for ${state.task}: pick one above.` : `No saved runs for ${state.task} in this data yet.`));
    } else kids.push(el("p", { class: "muted" }, "Pick a saved run to replay one of its attempts."));
    replayPane.replaceChildren(...kids);
  };

  const renderCode = () => {
    const kids = [el("h2", {}, "3 · Code diff + why it failed")];
    const at = state.run && state.run.attempts[state.at];
    if (!at) kids.push(el("p", { class: "muted" }, "Nothing selected."));
    else kids.push(
      el("h3", {}, at.passed ? "Passed" : "Failed"), failureP(at),
      el("h3", {}, "Diff vs previous attempt"),
      at.diff_from_previous ? diffView(at.diff_from_previous) : el("p", { class: "muted", id: "diff" }, "No previous attempt."),
      el("h3", {}, "Controller"), el("pre", { id: "code" }, at.controller_code));
    codePane.replaceChildren(...kids);
  };

  const renderGoal = () => {
    fillSelect();
    renderTemplates();
    const t = state.task && TEMPLATES.find(([k]) => k === state.task);
    goalPane.replaceChildren(el("h2", {}, "1 · Goal / templates"),
      el("p", { class: "muted" }, "Starter tasks. Click one to list its saved runs."), templates,
      el("label", { for: "run-select" }, "Saved run"), select,
      t ? el("p", { id: "play-goal" }, el("strong", {}, t[0]), `: ${t[1]}`) : null);
  };

  const renderAll = () => { renderGoal(); renderReplay(); renderCode(); syncHash(); };
  const pick = (i, refocus = false) => {
    state.at = i;
    renderAll();
    if (refocus) replayPane.querySelectorAll("#play-attempts button")[i]?.focus();
  };
  select.addEventListener("change", () => {
    state.run = runById(select.value);
    state.at = state.run && state.run.attempts.length ? 0 : null;
    route = { id: state.run ? state.run.run_id : null, attempt: null };
    renderAll();
  });

  renderGoal(); renderReplay(); renderCode();
  return [
    el("p", {}, el("a", { id: "play-back", href: "#/leaderboard" }, "← Leaderboard")),
    el("div", { id: "play" },
      el("p", { id: "play-banner", class: "play-banner" }, "Read-only preview: running agents from the browser comes in a later slice. This page only replays saved runs; nothing here executes code or writes to the server."),
      el("div", { class: "panes" }, goalPane, replayPane, codePane)),
  ];
}
