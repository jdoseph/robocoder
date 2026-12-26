// Tasks list (#/tasks) and task builder (#/tasks/new), docs/WEB_FIRST.md W7c.
import { show as showScene } from "../scenes3d.js";
import { NO_ANSWER, noAnswerPage, sessionInfo, withSession } from "../workbench.js";
import { el, errorSummary } from "./ui.js";

const text = (...kids) => el("p", { class: "wf-placeholder-body" }, ...kids);
const code = (s) => el("code", {}, s);
const count = (n, what) => `${n || "no"} ${what} ${n === 1 ? "task" : "tasks"}`;
const runnable = (sess, id) => Array.isArray(sess.tasks) && sess.tasks.includes(id); // what #/new offers, and POST /api/runs accepts
const canSave = (sess) => sess.capabilities?.loopback !== false; // saving, renaming and deleting are 403 under --allow-non-loopback
const label = (t) => (t.name ? `${t.name} (${t.id})` : t.id);
const newRunHref = (id) => `#/new?task=${encodeURIComponent(id)}`;
const serveNote = () => el("p", { class: "notice wf-serve-note" }, "Interactive actions on this page require ", code("robocoder serve"), ".");

export function render(ctx, parsed, stale) {
  return parsed.name === "tasks-new" ? renderBuilder(ctx, stale) : renderList(ctx, stale);
}

// ---- #/tasks
// A modal question about a saved task. The browser keeps the focus inside, closes it on Escape and gives the focus back.
// send() does the work, and its error stays in the dialog. done(result) comes after a success, also when the dialog was closed meanwhile.
// failed() comes when the dialog is closed after an error: the task may be gone, or the change made although no answer came.
function ask(section, { title, body, action, note, send, done, failed }) {
  const error = el("p", { class: "wf-field-error", role: "alert" });
  const cancel = el("button", { type: "button", class: "btn", autofocus: !body.some((n) => n.querySelector?.("[autofocus]")) }, "Cancel");
  const form = el("form", { novalidate: true }, el("h2", { id: "task-dialog-title" }, title), ...body, error,
    el("div", { class: "task-buttons" }, el("button", { type: "submit", class: "btn primary" }, action), cancel));
  const dialog = el("dialog", { class: "task-dialog", "aria-labelledby": "task-dialog-title", "aria-describedby": note }, form);
  cancel.addEventListener("click", () => dialog.close());
  dialog.addEventListener("close", () => {
    dialog.remove();
    if (error.textContent) failed();
  });
  let busy = false; // not `disabled`, which would drop keyboard focus
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (busy) return;
    busy = true;
    error.textContent = "";
    try {
      const result = await send();
      dialog.close();
      done(result);
    } catch (ex) {
      error.textContent = ex.message;
    } finally {
      busy = false;
    }
  });
  section.append(dialog);
  dialog.showModal();
}

// changed(said, id, word): the list is read again and `said` is announced; the focus goes to the button `word` of the row of `id`, if any.
function askRename(section, t, changed) {
  const input = el("input", { type: "text", id: "task-name", maxlength: "60", autocomplete: "off", autofocus: true, "aria-describedby": "task-name-hint" }); // MAX_NAME_LEN
  input.value = t.name || "";
  ask(section, {
    title: `Rename ${label(t)}`, action: "Save name",
    body: [el("div", { class: "wf-field" }, el("label", { for: "task-name" }, "Name"), input,
      el("p", { class: "muted", id: "task-name-hint" }, "Up to 60 characters. Leave it empty to show only the task id, which stays the same."))],
    send: () => post("/api/tasks/rename", { task_id: t.id, name: input.value }),
    done: ({ reply }) => changed(reply.name ? `Renamed ${t.id} to ${reply.name}.` : `Removed the name of ${t.id}.`, t.id),
    failed: () => changed("", t.id),
  });
  input.select();
}

function askDelete(section, t, changed) {
  ask(section, {
    title: "Delete this task?", action: "Delete task", note: "task-delete-note",
    body: [el("div", { id: "task-delete-note" }, el("p", {}, el("strong", {}, label(t))), el("p", {}, t.goal),
      el("p", {}, "Saved runs of it stay, but they cannot be replayed or regraded without the task."))],
    send: () => post("/api/tasks/delete", { task_id: t.id }),
    done: () => changed(`Deleted ${label(t)}.`),
    failed: () => changed("", t.id, "Delete"),
  });
}

function row(sess, t, section, changed) {
  const manage = (word, open) => {
    const button = el("button", { type: "button", class: "btn", "aria-label": `${word} ${label(t)}`, "data-word": word }, word);
    button.addEventListener("click", () => open(section, t, changed));
    return button;
  };
  return el("li", { "data-task": t.id },
    el("div", { class: "task-head" }, t.name && el("span", { class: "task-name" }, t.name), el("span", { class: "job-task" }, t.id), el("span", { class: "job-status" }, String(t.difficulty))),
    el("p", {}, t.goal),
    runnable(sess, t.id) ? el("a", { href: newRunHref(t.id) }, `Run ${label(t)}`)
      : el("p", { class: "muted" }, "To run it, in a terminal: ", code(`robocoder run --agent claude --task ${t.id}`)),
    t.builtin !== true && canSave(sess) && el("div", { class: "task-buttons" }, manage("Rename", askRename), manage("Delete", askDelete)));
}

function renderList(ctx, stale) {
  // The 3D scene has a foreman of its own; pages.css hides the 2D one while it shows.
  const scene = el("div", { class: "scene3d with-foreman", "aria-hidden": "true" }, el("img", { src: "scenes/cartpole.png", alt: "" }));
  const status = el("p", { class: "muted", role: "status" }, "Loading tasks…");
  const actions = el("div", { class: "wf-actions" },
    el("a", { class: "btn primary", href: "#/tasks/new" }, "Create a task"), el("a", { class: "btn", href: "#/leaderboard" }, "View leaderboard"));
  const section = el("section", { class: "card solo wf-placeholder tasks", "data-route": "tasks" },
    ctx.figure("neutral", "idle", 120), scene, el("h1", {}, "Tasks"), status, actions);
  ctx.app.replaceChildren(section);
  showScene(scene, "inspect");

  withSession(ctx, async (sess) => {
    if (!sess) {
      status.textContent = "";
      actions.before(text("This page is read-only. Opened from a running server, it lists the built-in and custom tasks."), serveNote());
      return;
    }
    status.textContent = "Loading tasks…"; // empty after a retry
    const body = el("div", { class: "tasks-body" });
    const trouble = text("Check that ", code("robocoder serve"), " is still running, then reload the page.");
    let asked = 0;
    const list = async (said = "") => {
      const turn = ++asked; // only the newest answer counts
      let tasks;
      try {
        // robocoder serve always sends capabilities. Specs that fake only the session do not, and have no list to ask for.
        if (!sess.capabilities) throw new Error("not robocoder serve");
        const res = await fetch("/api/tasks");
        if (!res.ok) throw new Error(String(res.status));
        tasks = (await res.json()).tasks.filter((t) => t && typeof t.id === "string" && typeof t.goal === "string");
      } catch {
        if (stale() || turn !== asked) return;
        body.remove();
        status.textContent = `${said}The task list could not be loaded.`;
        actions.before(trouble);
        return;
      }
      if (stale() || turn !== asked) return;
      const builtin = tasks.filter((t) => t.builtin === true), custom = tasks.filter((t) => t.builtin !== true);
      const group = (title, rows) => (rows.length ? [el("h2", { tabindex: "-1" }, title), el("ul", { class: "task-list" }, ...rows.map((t) => row(sess, t, section, changed)))] : []);
      status.textContent = `${said}${count(builtin.length, "built-in")}, ${count(custom.length, "custom")}.`;
      section.classList.add("listed");
      body.replaceChildren(...group("Built-in tasks", builtin), ...group("Custom tasks", custom));
      section.append(body);
    };
    const changed = async (said, id, word = "Rename") => {
      if (stale()) return;
      await list(said && `${said} `);
      if (stale() || document.activeElement !== document.body) return; // the new list took the focused button away, or the user is elsewhere
      const again = [...body.querySelectorAll("[data-task]")].find((li) => li.dataset.task === id)?.querySelector(`[data-word="${word}"]`);
      (again || body.querySelector(".task-list + h2") || section.querySelector("h1")).focus();
    };
    await list();
  }, (box) => {
    status.textContent = "";
    actions.before(box);
  });
}

// ---- #/tasks/new
// POST with a fresh CSRF token, so a restarted server does not refuse a page that was open before.
// check(session) may throw to send nothing.
async function post(path, body, key, check) {
  const sess = await sessionInfo();
  if (!sess) throw new Error(NO_ANSWER);
  check?.(sess);
  let res, reply = null;
  try {
    res = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": sess.csrf, ...(key ? { "X-Api-Key": key } : {}) },
      body: JSON.stringify(body),
    });
  } catch { throw new Error(NO_ANSWER); }
  try { reply = await res.json(); } catch { /* fixed text below */ }
  if (!res.ok || typeof reply?.task_id !== "string") throw new Error(reply && typeof reply.error === "string" ? reply.error : `The server answered ${res.status}.`);
  return { sess, reply };
}

function saveJson(name, value) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(value, null, 2) + "\n"], { type: "application/json" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
}

function renderBuilder(ctx, stale) {
  return withSession(ctx, (sess) => showBuilder(ctx, stale, sess), noAnswerPage(ctx, "tasks-new", "New task", "#/tasks", "Back to tasks"));
}

function showBuilder(ctx, stale, sess) {
  if (!sess) {
    ctx.app.replaceChildren(el("section", { class: "card solo wf-placeholder", "data-route": "tasks-new" },
      ctx.figure("neutral", "idle", 120), el("h1", {}, "New task"),
      text("This page is read-only. Opened from a running server, it turns a plain-English goal into a custom task."), serveNote(),
      el("div", { class: "wf-actions" }, el("a", { class: "btn primary", href: "#/tasks" }, "Back to tasks"))));
    return;
  }
  const field = (id, label, control, hint) => {
    control.id = id;
    if (hint) control.setAttribute("aria-describedby", `${id}-hint`);
    return el("div", { class: "wf-field" }, el("label", { for: id }, label), control, hint && el("p", { class: "muted", id: `${id}-hint` }, hint));
  };
  const option = (value, label) => el("option", { value }, label);
  const llms = ["anthropic", "openai"].filter((p) => Array.isArray(sess.providers) && sess.providers.includes(p));
  const goal = el("textarea", { maxlength: "1000", rows: "3" });
  const rig = el("select", {}, option("", "Choose from the goal"), option("arm_reach", "arm_reach: 2-link arm, reach a point"), option("block_push", "block_push: push a block on a table"));
  const drafter = el("select", {}, option("", "Keywords (no API key)"), ...llms.map((p) => option(p, `${p} model`)));
  const key = el("input", { type: "password", autocomplete: "off" });
  const model = el("input", { type: "text", autocomplete: "off", spellcheck: "false" });
  const keyField = field("task-key", "API key", key, " ");
  const llmFields = el("div", { class: "task-llm", hidden: true }, keyField,
    field("task-model", "Model", model, "Leave empty for the default model."));
  const errors = errorSummary({ id: "task-errors" });
  const status = el("p", { class: "muted", role: "status" });
  const preview = el("div", { id: "task-preview", class: "task-step", hidden: true });
  const confirmed = el("div", { id: "task-confirmed", class: "task-step", hidden: true });
  const form = el("form", { novalidate: true },
    field("task-goal", "Goal", goal, "For example: push the block to (0.1, 0.2) within 4 cm in 8 seconds"),
    field("task-rig", "Robot", rig),
    field("task-drafter", "Drafted by", drafter, "Keywords read directions, points, distances and times. A model reads freer text."),
    llmFields,
    el("div", {}, el("button", { type: "submit", class: "btn primary" }, "Draft task")));
  // Drafters the server has a key for (robocoder serve --use-env-keys): booleans only, the key itself never comes here.
  let envKeys = sess.env_keys;
  const serverKey = () => envKeys?.[drafter.value] === true;
  const showKey = () => {
    key.required = Boolean(drafter.value) && !serverKey();
    keyField.querySelector(".muted").textContent = (serverKey() ? "Optional: without a key here, the draft uses the server's key. A key you enter is kept" : "Kept")
      + " in this tab only and sent in a request header with each draft. Never saved.";
  };
  showKey();
  drafter.addEventListener("change", () => {
    llmFields.hidden = !drafter.value;
    key.value = model.value = ""; // they belong to the other provider
    showKey();
  });

  let busy = false; // not `disabled`, which would drop keyboard focus
  const work = async (label, job) => {
    if (busy) return;
    busy = true;
    errors.clearErrors();
    confirmed.hidden = true;
    status.textContent = label;
    try {
      const step = await job();
      if (stale()) return;
      step.hidden = false;
      step.querySelector("h2").focus();
    } catch (e) {
      if (!stale()) errors.setErrors([{ message: e.message }]);
    } finally {
      status.textContent = "";
      busy = false;
    }
  };
  const fill = (step, title, ...kids) => {
    step.replaceChildren(el("h2", { tabindex: "-1" }, title), ...kids);
    return step;
  };

  const fileName = (draft) => (/^[0-9a-f]{64}$/.test(draft.spec_hash) ? `spec_${draft.spec_hash.slice(0, 12)}.json` : "spec.json");
  const download = (draft) => {
    const button = el("button", { type: "button", class: "btn" }, "Download spec");
    button.addEventListener("click", () => saveJson(fileName(draft), draft.spec));
    return button;
  };
  const confirm = (draft) => work("Saving the task…", async () => {
    const { reply } = await post("/api/spec/approve", { spec: draft.spec, confirmed_spec_hash: draft.spec_hash });
    return fill(confirmed, "Task saved", el("p", {}, code(reply.task_id), " is now in the task list."),
      el("div", {}, el("a", { class: "btn primary", href: newRunHref(reply.task_id) }, "Run it"), " ", download(draft)));
  });
  const savingOff = (draft) => [
    el("p", {}, "Saving is off on this server, because it was started with ", code("--allow-non-loopback"), ". To run this task, download its spec file, then use a terminal:"),
    el("pre", {}, `robocoder run --agent claude --spec ${fileName(draft)}`),
    el("div", {}, download(draft))];

  form.addEventListener("submit", (e) => {
    e.preventDefault();
    if (busy) return;
    const missing = [];
    if (!goal.value.trim()) missing.push({ fieldId: goal.id, message: "Enter a goal" });
    if (drafter.value && !key.value.trim() && !serverKey()) missing.push({ fieldId: key.id, message: "Enter an API key" });
    else if (drafter.value && !/^[!-~]*$/.test(key.value.trim())) missing.push({ fieldId: key.id, message: "Copy the API key again: it has a space or a character that keys do not have" });
    if (missing.length) { errors.setErrors(missing); return; }
    const asked = goal.value.trim();
    const body = { goal: asked, ...(rig.value && { rig: rig.value }), ...(drafter.value && { drafter: drafter.value }), ...(model.value.trim() && { model: model.value.trim() }) };
    const typed = drafter.value && key.value.trim();
    preview.hidden = true;
    work("Drafting the task…", async () => {
      const { sess: now, reply } = await post("/api/spec/draft", body, typed, (fresh) => {
        envKeys = fresh.env_keys;
        showKey();
        if (body.drafter && !typed && envKeys?.[body.drafter] !== true) throw new Error(`The server was restarted and has no key for ${body.drafter} now. Enter your API key, then try again.`);
      });
      const button = el("button", { type: "button", class: "btn primary" }, "Confirm");
      button.addEventListener("click", () => confirm(reply));
      const fact = (name, ...value) => [el("dt", {}, name), el("dd", {}, ...value)];
      const notes = Array.isArray(reply.notes) ? reply.notes.map(String) : [];
      return fill(preview, "Check the task",
        el("p", {}, "Runs are graded by the checked task below, not by your words. If it is not what you meant, change the goal and draft again."),
        el("dl", {}, ...fact("Your goal", asked), ...fact("Checked task", el("strong", {}, String(reply.english))),
          ...(notes.length ? fact("Drafter's notes", el("ul", {}, ...notes.map((n) => el("li", {}, n)))) : []),
          ...fact("Task id", code(String(reply.task_id))), ...fact("Spec hash", code(String(reply.spec_hash)))),
        el("details", {}, el("summary", {}, "Spec JSON"), el("pre", {}, JSON.stringify(reply.spec, null, 2))),
        ...(!canSave(now) ? savingOff(reply) : [el("div", {}, button)]));
    });
  });

  ctx.app.replaceChildren(el("section", { class: "card task-builder", "data-route": "tasks-new" }, el("div", { class: "task-column" },
    el("div", { class: "task-title" }, ctx.figure("neutral", "idle", 40), el("h1", {}, "New task")),
    el("p", {}, "Describe a goal in plain English. You get a draft to check.", canSave(sess) && " Confirm saves it as a task that you can run."),
    errors, form, status, preview, confirmed)));
}
