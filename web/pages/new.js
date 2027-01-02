// New run page (#/new), moved out of web/workbench.js (docs/WEB_FIRST.md W0c).
// The models offered per provider and CLI agent come from the server (robocoder/agents/models.py).
// "Who writes the code" (cliagents.js) offers the CLIs that robocoder serve found; without its answer the Agent list in Advanced does.
// Basic: task, provider, model, attempts, key. Advanced (W4b): the CLI agents, trials and more tasks, all with working defaults.
import { NO_ANSWER, noAnswerPage, sessionInfo, startLive, withSession } from "../workbench.js";
import { PROVIDERS, taskLabel } from "./session.js";
import { cliCards, cliRows } from "./cliagents.js";
import { openrouterCard, openrouterModels } from "./openrouter.js";
import { sandboxStatus } from "./sandbox.js";
import { errorSummary } from "./ui.js";

const CLI_AGENTS = { claude: "Claude Code (claude)", agy: "Antigravity CLI (agy)", grok: "Grok Build (grok)", codex: "Codex (codex)", gemini: "Gemini CLI (gemini)", cursor: "Cursor CLI (cursor)", aider: "Aider (aider)" };
const MODEL_RE = /^[A-Za-z0-9][A-Za-z0-9._:/-]{0,63}$/; // MODEL_RE, MAX_ATTEMPTS and MAX_TRIALS in robocoder/runs.py
const MAX = 8;
const KEPT = "robocoder-new-run"; // sessionStorage: the task and attempts while the browser is at OpenRouter. Never a key.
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
  // One field: label, hint, control, and errorSummary() puts its error under the control.
  const field = (input, text, hint) => {
    if (hint) {
      hint.id = `${input.id}-hint`;
      input.setAttribute("aria-describedby", hint.id);
    }
    return el("div", { class: "wf-field" }, el("label", { for: input.id }, text), hint, input);
  };
  const hintText = (text) => el("p", { class: "hint" }, text);
  const opt = (v, on, text = v) => el("option", { value: v, ...(on ? { selected: "" } : {}) }, text);
  const providers = Array.isArray(sess.providers) ? sess.providers.map(String) : [];
  const tasks = Array.isArray(sess.tasks) ? sess.tasks.map(String) : [];
  const err = el("p", { class: "err", role: "alert", hidden: "" });
  const problems = errorSummary(); // in the page only while it shows, so the form never holds two alerts
  const f = {
    task: el("select", { id: "nr-task", name: "task" }, ...tasks.map((t) => opt(t, t === task, taskLabel(t)))),
    provider: el("select", { id: "nr-provider", name: "provider" }, ...providers.map((p) => opt(p, p === agent, PROVIDERS[p] || p))),
    model: el("select", { id: "nr-model", name: "model" }),
    other: el("input", { id: "nr-model-other", name: "model-other", type: "text", autocomplete: "off", autocapitalize: "off", spellcheck: "false", required: "" }),
    attempts: el("input", { id: "nr-attempts", name: "attempts", type: "number", min: "1", max: String(MAX), value: "5" }),
    key: el("input", { id: "nr-key", name: "key", type: "password", autocomplete: "off" }),
    agent: el("select", { id: "nr-agent", name: "agent" }, el("option", { value: "" }, "The provider above, with your API key"),
      ...Object.entries(CLI_AGENTS).map(([v, name]) => el("option", { value: v, ...(v === agent ? { selected: "" } : {}) }, name))),
    trials: el("input", { id: "nr-trials", name: "trials", type: "number", min: "1", max: String(MAX), value: "1" }),
  };
  const more = (tasks.length > 1 ? tasks : []).map((t) => el("input", { type: "checkbox", name: "more", value: t }));
  const keyHint = hintText(""), otherHint = hintText(""), modelHint = hintText("");
  const otherField = field(f.other, "Model id", otherHint);
  let who = "", example = ""; // whose ids they are and a real one, for the hint and the errors of that field
  let catalog; // OpenRouter's own list: undefined until asked for, null when there is none
  const viaOpenrouter = () => !f.agent.value && f.provider.value === "openrouter";
  const fillModels = (keep = "") => {
    const list = sess.models?.[f.agent.value || f.provider.value], short = Array.isArray(list) ? list : [];
    const groups = viaOpenrouter() && catalog?.live ? catalog.groups : null;
    const models = groups ? groups.flatMap((g) => g.models) : short;
    const first = (models.find((m) => m.id === short[0]?.id) ?? models[0])?.id;
    const on = models.some((m) => m.id === keep) ? keep : first;
    const option = (m) => opt(m.id, m.id === on, m.id === first ? `${m.label} (default)` : m.label);
    f.model.replaceChildren(...(groups ? groups.map((g) => el("optgroup", { label: g.maker }, ...g.models.map(option))) : models.map(option)), opt("", !models.length, "Another model"));
    f.other.value = "";
    modelHint.textContent = !viaOpenrouter() || catalog === undefined ? "" : groups ? `${models.length} models from OpenRouter.`
      : "OpenRouter's full list could not be loaded, so this is a short one. Another model takes any id.";
    modelHint.hidden = !modelHint.textContent;
    if (viaOpenrouter() && catalog === undefined && sess.openrouter) loadCatalog();
    const real = models.find((m) => m.id !== "default");
    example = real ? `, for example ${real.id}` : "";
    who = CLI_AGENTS[f.agent.value]?.replace(/ \(.*/, "") || PROVIDERS[f.provider.value] || "the provider";
    otherHint.textContent = `As ${who} writes it${example}.`;
  };
  let asked = false;
  const loadCatalog = async () => {
    if (asked) return;
    asked = true;
    catalog = await openrouterModels();
    if (stale() || !viaOpenrouter()) return;
    const typed = f.model.value === "" && f.other.value; // a model id being typed is left alone
    fillModels(f.model.value);
    if (typed) { f.model.value = ""; f.other.value = typed; }
    sync();
  };
  // "" when the CLI agent is to use its own default
  const modelId = () => (f.model.value === "" ? f.other.value.trim() : f.model.value === "default" ? "" : f.model.value);
  const plan = el("p", { class: "hint", id: "nr-plan", role: "status" });
  const sandbox = el("div", { id: "nr-sandbox", role: "status", ...(sess.sandbox?.ready === false ? { class: "callout" } : { class: "hint" }) });
  const chosen = () => [f.task.value, ...more.filter((c) => c.checked && c.value !== f.task.value).map((c) => c.value)];
  // Providers the server has a key for (robocoder serve --use-env-keys): booleans only, the key itself never comes here.
  let envKeys = sess.env_keys;
  let cards = null; // "Who writes the code", once the server has said which CLIs it has
  const account = (provider = f.provider.value) => provider === "openrouter" && Boolean(connection?.connected);
  const serverKey = (provider = f.provider.value) => account(provider) || envKeys?.[provider] === true;
  const inRange = (input) => Number.isInteger(input.valueAsNumber) && input.valueAsNumber >= 1 && input.valueAsNumber <= MAX;

  const sync = () => {
    const cli = f.agent.value;
    f.provider.disabled = f.key.disabled = Boolean(cli);
    for (const n of [connection?.node, f.provider.parentElement, f.key.parentElement]) if (n) n.hidden = Boolean(cli && cards); // with the cards it is clear why
    if (!cli && !cards) sandbox.replaceChildren(); // a model called with a key starts no program on this computer
    else if (!sandbox.hasChildNodes()) sandbox.replaceChildren(...sandboxStatus(sess.sandbox));
    sandbox.hidden = !sandbox.hasChildNodes();
    otherField.hidden = f.model.value !== "";
    f.key.required = !cli && !serverKey(); // announced only: check() reports what is missing
    connection?.update({ chosen: viaOpenrouter() });
    f.agent.options[0].textContent = `The provider above, with ${f.key.value || !serverKey() ? "your API key" : account() ? "your OpenRouter account" : "the server's key"}`;
    keyHint.textContent = cli ? `Not needed: ${cli} uses its own login on this computer.`
      : (serverKey() ? `Optional: without a key here, the run uses ${account() ? "your OpenRouter account" : "the server's key"}. A key you enter is kept` : "Kept") + " in this tab only and sent only in a request header. Never saved or shown again.";
    for (const c of more) c.parentElement.hidden = c.value === f.task.value; // the main task always runs
    const n = chosen().length, trials = inRange(f.trials) ? f.trials.valueAsNumber : 1;
    plan.textContent = n * trials === 1 ? "" : `${n} ${n === 1 ? "task" : "tasks"}, ${trials} ${trials === 1 ? "trial" : "trials"} each: ${n * trials} runs`
      + `${inRange(f.attempts) ? `, up to ${f.attempts.value} ${f.attempts.valueAsNumber === 1 ? "attempt" : "attempts"} each` : ""}.`;
    plan.hidden = !plan.textContent;
  };

  const check = () => {
    const cli = f.agent.value, model = modelId(), items = [];
    const bad = (input, message) => items.push({ fieldId: input.id, message });
    if (f.model.value === "" && !MODEL_RE.test(model)) {
      bad(f.other, !model ? `Enter a model id${example}.`
        : /\s/.test(model) ? `A model id has no spaces. Enter it as ${who} writes it${example}.`
          : `This is not a model id. Copy it from ${who}'s list of models${example}.`);
    }
    if (!inRange(f.attempts)) bad(f.attempts, `Enter a number of attempts from 1 to ${MAX}.`);
    if (!cli && !f.key.value && !serverKey()) bad(f.key, "Enter your API key.");
    if (!inRange(f.trials)) bad(f.trials, `Enter a number of trials from 1 to ${MAX}.`);
    return items;
  };

  // Only what differs from the server's defaults is added, so a run of one task with a key is the same request as ever.
  const request = () => {
    const names = chosen(), cli = f.agent.value, model = modelId(), trials = f.trials.valueAsNumber;
    return {
      ...(names.length > 1 ? { tasks: names } : { task_id: names[0] }),
      ...(trials > 1 ? { trials } : {}),
      ...(cli ? { agent: cli, ...(model ? { model } : {}) } : { provider: f.provider.value, model }),
      max_attempts: f.attempts.valueAsNumber,
    };
  };

  let csrf = sess.csrf;
  // POST {} to one of the server's own addresses. Asks once more with the new token if the server was restarted.
  const post = async (path) => {
    const ask = () => fetch(path, { method: "POST", headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf }, body: "{}" }).catch(() => { throw new Error(NO_ANSWER); });
    let res = await ask();
    if (res.status === 403) {
      const now = await sessionInfo();
      if (now && now.csrf !== csrf) {
        csrf = now.csrf;
        res = await ask();
      }
    }
    const j = await res.json().catch(() => null);
    const reason = [409, 500].includes(res.status) && typeof j?.error === "string" && j.error !== "server error"; // written for the page
    if (!res.ok) throw new Error(reason ? j.error : `The server refused this (${res.status}). Reload the page, then try again.`);
    return j ?? {};
  };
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
        connection?.update({ connected: now.openrouter?.connected === true, keptIn: now.openrouter?.kept_in, chosen: viaOpenrouter() });
        sync();
        if (!body.agent && !key && !serverKey(body.provider)) throw new Error(`The server was restarted and has no key for ${body.provider} now. Enter your API key, then try again.`);
        try { return await startLive(csrf, body, key); } catch (again) { if (again.status !== 403) throw again; ex = again; }
      }
      throw body.tasks || body.trials || body.agent ? new Error(LOCAL_ONLY) : ex;
    }
  };

  const agentField = field(f.agent, "Agent", hintText("A coding agent must be installed and logged in on this computer. The Model list above follows this choice."));
  const advanced = el("details", { id: "nr-advanced", ...(CLI_AGENTS[agent] ? { open: "" } : {}) }, el("summary", {}, "Advanced"),
    agentField,
    field(f.trials, "Trials per task", hintText(`How often each task is run from the start, from 1 to ${MAX}.`)),
    more.length ? el("fieldset", {}, el("legend", {}, "Also run these tasks"), ...more.map((c) => el("label", {}, c, taskLabel(c.value)))) : null);
  const outcome = params.get("openrouter");
  const connection = sess.openrouter && providers.includes("openrouter") ? openrouterCard({
    el, info: sess.openrouter, outcome, post,
    leave: () => { try { sessionStorage.setItem(KEPT, JSON.stringify({ task: f.task.value, attempts: f.attempts.value })); } catch { /* the form starts empty */ } },
    use: () => { f.provider.value = "openrouter"; f.provider.dispatchEvent(new Event("input", { bubbles: true })); f.model.focus(); },
    changed: () => sync(),
  }) : null;
  if (outcome !== null) {
    history.replaceState(history.state, "", location.href.replace(/&openrouter=[^&]*/, "")); // said once, not again after a reload
    try {
      const kept = JSON.parse(sessionStorage.getItem(KEPT));
      if (tasks.includes(kept?.task)) f.task.value = kept.task;
      if (/^[1-8]$/.test(kept?.attempts)) f.attempts.value = kept.attempts;
      sessionStorage.removeItem(KEPT);
    } catch { /* the form starts empty */ }
  } else if (!agent && connection?.connected && !serverKey()) f.provider.value = "openrouter"; // the one that can run without a key
  const submit = el("button", { type: "submit", class: "btn primary", id: "nr-start" }, "Start run");
  const title = head(el, "New run");
  const form = el("form", { id: "newrun-form", novalidate: "" }, title,
    field(f.task, "Task"), connection?.node, field(f.provider, "Provider"), field(f.model, "Model", modelHint), otherField,
    field(f.attempts, "Attempts", hintText(`How often the model may try to solve the task, from 1 to ${MAX}.`)),
    field(f.key, "API key", keyHint), advanced, sandbox, plan, err, submit);
  let shown = [];
  const showProblems = (items) => {
    shown = items;
    problems.remove();
    if (items.length > 1) title.after(problems); // a single error is only shown beside its field
    problems.setErrors(items, { focus: false });
  };
  form.addEventListener("input", (e) => {
    if (e.target.name === "who") return; // its change event sets f.agent, which comes here
    if (e.target === f.provider || e.target === f.agent) fillModels();
    if (e.target === f.provider) f.key.value = ""; // it belongs to the other provider
    sync();
    if (![f.provider, f.agent, f.model].includes(e.target)) return;
    const now = check(), left = shown.filter((i) => now.some((n) => n.fieldId === i.fieldId)); // the others were about the old choice
    if (left.length < shown.length) showProblems(left);
  });
  let busy = false; // not `disabled`, which would drop keyboard focus
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (busy) return;
    err.hidden = true;
    const items = check();
    showProblems(items);
    if (items.length) {
      if (items.some((i) => i.fieldId === "nr-trials")) advanced.open = true;
      document.getElementById(items[0].fieldId).focus();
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
  fillModels();
  sync();
  ctx.app.replaceChildren(el("section", { class: "card", id: "newrun" }, form));
  if (sess.capabilities?.cli_agents !== true) return;
  const looking = el("p", { class: "hint", id: "nr-looking" }, "Looking for coding agents on this computer…");
  f.task.parentElement.after(looking);
  cliRows().then((rows) => {
    looking.remove();
    if (stale() || !rows) return;
    const pick = (id) => {
      f.agent.value = id;
      f.agent.dispatchEvent(new Event("input", { bubbles: true }));
    };
    sandbox.removeAttribute("role"); // the cards have their own status line
    cards = cliCards({ el, rows, chosen: f.agent.value, sandbox, post, pick, gone: stale });
    f.task.parentElement.after(cards);
    agentField.hidden = true;
    if (CLI_AGENTS[agent] && !err.textContent && !shown.length) advanced.open = false; // it was open only to show the Agent list
    sync();
  });
}
