// Start page (#/start, docs/WEB_FIRST.md W6b): one button that starts the keyless demo.
import { noAnswerPage, startDemo, withSession } from "../workbench.js";
import { taskLabel } from "./session.js";
import { el } from "./ui.js";

const DEFAULT_TASK = "cartpole_balance";
const text = (...kids) => el("p", { class: "wf-placeholder-body" }, ...kids);

export function render(ctx, parsed, stale) {
  return withSession(ctx, (sess) => showStart(ctx, stale, sess), noAnswerPage(ctx, "start", "First run"));
}

function showStart(ctx, stale, sess) {
  const show = (...kids) => ctx.app.replaceChildren(el("section", { class: "card solo wf-placeholder", "data-route": "start" },
    ctx.figure("neutral", "idle", 120), el("h1", {}, "First run"), ...kids));
  if (!sess) {
    show(el("p", { class: "notice wf-serve-note" }, "The demo needs ", el("code", {}, "robocoder serve"), ". This page is read-only."),
      text("Run ", el("code", {}, "robocoder serve"), " and open this page from there, or look at the saved runs."),
      el("div", { class: "wf-actions" }, el("a", { class: "btn primary", href: "#/" }, "View saved runs")));
    return;
  }
  const tasks = Array.isArray(sess.tasks) ? sess.tasks.map(String) : [];
  const task = el("select", { id: "demo-task" }, ...tasks.map((t) => el("option", { value: t, selected: t === DEFAULT_TASK }, taskLabel(t))));
  const button = el("button", { type: "button", class: "btn primary" }, "Try a demo");
  const err = el("p", { class: "error", role: "alert", hidden: true });
  let busy = false; // not `disabled`, which would drop keyboard focus
  button.addEventListener("click", async () => {
    if (busy) return;
    busy = true;
    err.hidden = true;
    button.textContent = "Starting…";
    try {
      await startDemo(task.value);
      if (!stale()) location.hash = "#/run/live"; // the user may have navigated away while the POST was in flight
    } catch (ex) {
      err.textContent = ex.message;
      err.hidden = false;
    }
    button.textContent = "Try a demo";
    busy = false;
  });
  show(text("The demo shows what a run looks like. It needs no API key. It runs the baseline, a controller that does nothing, so it does not solve the task."),
    el("div", { class: "wf-field" }, el("label", { for: "demo-task" }, "Task"), task),
    err,
    el("div", { class: "wf-actions" }, button, el("a", { class: "btn", href: "#/new" }, "Use your own model")));
}
