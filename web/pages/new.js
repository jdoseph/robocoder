// New run page (#/new), moved out of web/workbench.js (docs/WEB_FIRST.md W0c).
// Pure move: #nr-* ids and behavior are unchanged; W4b/W4c will extend this form.
import { noAnswerPage, startLive, withSession } from "../workbench.js";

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
  const form = el("form", { id: "newrun-form" }, head(el, "New run"),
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
