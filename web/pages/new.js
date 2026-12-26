// New run page (#/new), moved out of web/workbench.js (docs/WEB_FIRST.md W0c).
// Basic: task, provider, model, attempts, key. Advanced (W4b): the CLI agents, trials and more tasks, all with working defaults.
import { NO_ANSWER, noAnswerPage, sessionInfo, startLive, withSession } from "../workbench.js";
import { errorSummary } from "./ui.js";

const CLI_AGENTS = { claude: "Claude Code (claude)", agy: "Antigravity CLI (agy)" };
const MODEL_RE = /^[A-Za-z0-9][A-Za-z0-9._:/-]{0,63}$/; // MODEL_RE, MAX_ATTEMPTS and MAX_TRIALS in robocoder/runs.py
const MAX = 8;
const LOCAL_ONLY = "This run needs the local server on this computer. This server was started with --allow-non-loopback, so it takes only one task, "
  + "one trial and a provider with your own API key. Start robocoder serve on this computer without that option, or set Advanced back to those choices.";

// The heading with foreman waving beside it, decorative (docs/MASCOT.md).
const head = (el, text) => el("div", { class: "newhead" }, el("h1", {}, text), el("img", { src: "mascot/pose-waving.png", width: "104", height: "104", alt: "" }));

export function render(ctx, parsed, stale) {
  ctx.setNav(null);
  return withSession(ctx, (sess) => show(ctx, parsed.params, stale, sess), noAnswerPage(ctx, "new", "New run"));
}

function show(ctx, params, stale, sess) {
  const { el } = ctx;
  if (!sess) {
    ctx.app.replaceChildren(el("section", { class: "card", id: "newrun" }, el("div", { id: "newrun-static" }, head(el, "Start a run"),
      el("p", { class: "notice" }, "Starting a run needs ", el("code", {}, "robocoder serve"), ". This page is read-only."),
      el("p", { class: "hint" }, "Run ", el("code", {}, "robocoder serve"), " and open this page from there, or look at the saved runs."),
      el("a", { class: "btn primary", id: "to-runs", href: "#/" }, "View saved runs"))));
    return;
  }
  const agent = params.get("agent") || "", task = params.get("task") || "";
  const opt = (v, on, text = v) => el("option", { value: v, ...(on ? { selected: "" } : {}) }, text);
  const providers = Array.isArray(sess.providers) ? sess.providers.map(String) : [];
  const tasks = Array.isArray(sess.tasks) ? sess.tasks.map(String) : [];
  const label = (t) => (sess.task_names?.[t] ? `${sess.task_names[t]} (${t})` : t); // a saved custom task may have a name
  const err = el("p", { class: "err", role: "alert", hidden: "" });
  const problems = errorSummary(); // in the page only while it shows, so the form never holds two alerts
  const f = {
    task: el("select", { id: "nr-task", name: "task" }, ...tasks.map((t) => opt(t, t === task, label(t)))),
    provider: el("select", { id: "nr-provider", name: "provider" }, ...providers.map((p) => opt(p, p === agent))),
    model: el("input", { id: "nr-model", name: "model", type: "text", autocomplete: "off", spellcheck: "false" }),
    attempts: el("input", { id: "nr-attempts", name: "attempts", type: "number", min: "1", max: String(MAX), value: "5" }),
    key: el("input", { id: "nr-key", name: "key", type: "password", autocomplete: "off" }),
    agent: el("select", { id: "nr-agent", name: "agent" }, el("option", { value: "" }, "The provider above, with your API key"),
      ...Object.entries(CLI_AGENTS).map(([v, name]) => el("option", { value: v, ...(v === agent ? { selected: "" } : {}) }, name))),
    trials: el("input", { id: "nr-trials", name: "trials", type: "number", min: "1", max: String(MAX), value: "1" }),
  };
  const more = (tasks.length > 1 ? tasks : []).map((t) => el("input", { type: "checkbox", name: "more", value: t }));
  const modelLabel = el("span", {}), keyHint = el("span", { class: "hint" });
  const plan = el("p", { class: "hint", id: "nr-plan", role: "status" });
  const chosen = () => [f.task.value, ...more.filter((c) => c.checked && c.value !== f.task.value).map((c) => c.value)];
  // Providers the server has a key for (robocoder serve --use-env-keys): booleans only, the key itself never comes here.
  let envKeys = sess.env_keys;
  const serverKey = (provider = f.provider.value) => envKeys?.[provider] === true;
  const inRange = (input) => Number.isInteger(input.valueAsNumber) && input.valueAsNumber >= 1 && input.valueAsNumber <= MAX;

  const sync = () => {
    const cli = f.agent.value;
    f.provider.disabled = f.key.disabled = Boolean(cli);
    f.model.required = !cli; // announced only: check() reports what is missing
    f.key.required = !cli && !serverKey();
    f.agent.options[0].textContent = `The provider above, with ${serverKey() && !f.key.value ? "the server's key" : "your API key"}`;
    modelLabel.textContent = cli ? "Model (optional)" : "Model";
    keyHint.textContent = cli ? `Not needed: ${cli} uses its own login on this computer.`
      : (serverKey() ? "Optional: without a key here, the run uses the server's key. A key you enter is kept" : "Kept") + " in this tab only and sent only in a request header. Never saved or shown again.";
    for (const c of more) c.parentElement.hidden = c.value === f.task.value; // the main task always runs
    const n = chosen().length, trials = inRange(f.trials) ? f.trials.valueAsNumber : 1;
    plan.textContent = n * trials === 1 ? "" : `${n} ${n === 1 ? "task" : "tasks"}, ${trials} ${trials === 1 ? "trial" : "trials"} each: ${n * trials} runs`
      + `${inRange(f.attempts) ? `, up to ${f.attempts.value} ${f.attempts.valueAsNumber === 1 ? "attempt" : "attempts"} each` : ""}.`;
    plan.hidden = !plan.textContent;
  };

  const check = () => {
    const cli = f.agent.value, model = f.model.value.trim(), items = [];
    const bad = (input, message) => items.push({ fieldId: input.id, message });
    if (!model && !cli) bad(f.model, "Enter a model name.");
    else if (model && !MODEL_RE.test(model)) bad(f.model, "Model: use up to 64 letters, digits and . _ : / - and start with a letter or digit.");
    if (!inRange(f.attempts)) bad(f.attempts, `Attempts: enter a whole number from 1 to ${MAX}.`);
    if (!cli && !f.key.value && !serverKey()) bad(f.key, "Enter your API key.");
    if (!inRange(f.trials)) bad(f.trials, `Trials: enter a whole number from 1 to ${MAX}.`);
    return items;
  };

  // Only what differs from the server's defaults is added, so a run of one task with a key is the same request as ever.
  const request = () => {
    const names = chosen(), cli = f.agent.value, model = f.model.value.trim(), trials = f.trials.valueAsNumber;
    return {
      ...(names.length > 1 ? { tasks: names } : { task_id: names[0] }),
      ...(trials > 1 ? { trials } : {}),
      ...(cli ? { agent: cli, ...(model ? { model } : {}) } : { provider: f.provider.value, model }),
      max_attempts: f.attempts.valueAsNumber,
    };
  };

  let csrf = sess.csrf;
  const send = async (body, key) => {
    try {
      return await startLive(csrf, body, key);
    } catch (ex) {
      if (ex.status !== 403) throw ex;
      const now = await sessionInfo();
      if (!now) throw new Error(NO_ANSWER);
      if (now.csrf !== csrf) { // the server was restarted since the page was opened: the refusal was about the old token
        csrf = now.csrf;
        envKeys = now.env_keys;
        sync();
        if (!body.agent && !key && !serverKey(body.provider)) throw new Error(`The server was restarted and has no key for ${body.provider} now. Enter your API key, then try again.`);
        try { return await startLive(csrf, body, key); } catch (again) { if (again.status !== 403) throw again; ex = again; }
      }
      throw body.tasks || body.trials || body.agent ? new Error(LOCAL_ONLY) : ex;
    }
  };

  const advanced = el("details", { id: "nr-advanced", ...(CLI_AGENTS[agent] ? { open: "" } : {}) }, el("summary", {}, "Advanced"),
    el("label", {}, "Agent", f.agent, el("span", { class: "hint" }, "claude and agy must be installed and logged in on this computer.")),
    el("label", {}, "Trials per task", f.trials),
    more.length ? el("fieldset", {}, el("legend", {}, "Also run these tasks"), ...more.map((c) => el("label", {}, c, label(c.value)))) : null);
  const submit = el("button", { type: "submit", class: "btn primary", id: "nr-start" }, "Start run");
  const title = head(el, "New run");
  const form = el("form", { id: "newrun-form", novalidate: "" }, title,
    el("label", {}, "Task", f.task), el("label", {}, "Provider", f.provider), el("label", {}, modelLabel, f.model), el("label", {}, "Attempts", f.attempts),
    el("label", {}, "API key", f.key, keyHint), advanced, plan, err, submit);
  form.addEventListener("input", sync);
  let busy = false; // not `disabled`, which would drop keyboard focus
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (busy) return;
    err.hidden = true;
    problems.clearErrors();
    problems.remove();
    const items = check();
    if (items.length) {
      if (items.some((i) => i.fieldId === "nr-trials")) advanced.open = true;
      title.after(problems);
      problems.setErrors(items);
      return;
    }
    busy = true;
    submit.setAttribute("aria-disabled", "true");
    try {
      await send(request(), f.agent.value ? "" : f.key.value);
      f.key.value = "";
      if (!stale()) location.hash = "#/run/live"; // the user may have navigated away while the POST was in flight
    } catch (ex) {
      err.textContent = ex.message;
      err.hidden = false;
      submit.removeAttribute("aria-disabled");
      busy = false;
    }
  });
  sync();
  ctx.app.replaceChildren(el("section", { class: "card", id: "newrun" }, form));
}
