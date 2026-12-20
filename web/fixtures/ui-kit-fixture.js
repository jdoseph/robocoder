// Fixture harness for web/pages/ui.js (W0b). Strict CSP: no inline script or style.
import { emptyState, errorSummary, statusLine } from "../pages/ui.js";

const emptyMount = document.getElementById("mount-empty");
const formMount = document.getElementById("mount-form");
const statusMount = document.getElementById("mount-status");

// 1. emptyState()
let demoClicked = 0;
const demoCount = document.createElement("p");
demoCount.id = "empty-action-count";
demoCount.textContent = "0";
const empty = emptyState({
  id: "demo-empty",
  heading: "No jobs yet",
  headingTag: "h2",
  body: "Start a run or try a demo to see live progress here.",
  needsServer: true,
  action: {
    id: "empty-primary",
    label: "Start a demo",
    onClick: () => {
      demoClicked += 1;
      demoCount.textContent = String(demoClicked);
    },
  },
  secondary: { id: "empty-secondary", label: "Browse tasks", href: "../index.html#/tasks" },
});
emptyMount.append(empty, demoCount);

// 2. errorSummary() + form with two fields (task + API key)
const form = document.createElement("form");
form.id = "demo-form";
form.noValidate = true;

const summary = errorSummary({ id: "demo-errors", heading: "Fix these before starting" });

const mkField = (id, labelText, type = "text") => {
  const wrap = document.createElement("div");
  wrap.className = "wf-field";
  const label = document.createElement("label");
  label.setAttribute("for", id);
  label.textContent = labelText;
  const input = document.createElement("input");
  input.id = id;
  input.name = id;
  input.type = type;
  wrap.append(label, input);
  return { wrap, input };
};

const modelField = mkField("field-model", "Model");
const keyField = mkField("field-key", "API key", "password");
const submitBtn = document.createElement("button");
submitBtn.type = "submit";
submitBtn.id = "demo-submit";
submitBtn.className = "btn primary";
submitBtn.textContent = "Submit";

form.append(summary, modelField.wrap, keyField.wrap, submitBtn);
form.addEventListener("submit", (e) => {
  e.preventDefault();
  const problems = [];
  if (!modelField.input.value.trim()) {
    problems.push({ fieldId: "field-model", message: "Enter a model name." });
  }
  if (!keyField.input.value.trim()) {
    problems.push({ fieldId: "field-key", message: "Paste your API key." });
  }
  if (problems.length) {
    summary.setErrors(problems, { focus: true });
  } else {
    summary.clearErrors();
    liveStatus.setStatus("Form accepted", { detail: "Ready to start", kind: "ok" });
  }
});
formMount.append(form);

// 3. statusLine()
const liveStatus = statusLine({ id: "demo-status", text: "Idle", detail: "Waiting for a job" });
const tickBtn = document.createElement("button");
tickBtn.type = "button";
tickBtn.id = "btn-tick";
tickBtn.className = "btn";
tickBtn.textContent = "Advance status";
let step = 0;
tickBtn.addEventListener("click", () => {
  step += 1;
  liveStatus.setStatus(`Running attempt ${step} of 5`, { detail: `Evaluating seed ${step} of 3`, kind: "running" });
});
statusMount.append(liveStatus, tickBtn);
