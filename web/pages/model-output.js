// "Model output" of one attempt: why the model stopped, its reply as it came, and the code taken from it, in a modal dialog.
// What a model wrote is untrusted: it goes in as text nodes only.
import { sandboxActions } from "./sandbox.js";
import { el } from "./ui.js";

const count = (n) => (Number.isInteger(n) && n >= 0 ? n.toLocaleString("en-US") : null);
const sentence = (s) => s && s[0].toUpperCase() + s.slice(1);
const str = (v) => (typeof v === "string" && v ? v : null);

function tokens(d) {
  const [i, o] = [count(d.input_tokens), count(d.output_tokens)];
  const used = i && o ? `${i} tokens in, ${o} tokens out` : i ? `${i} tokens in` : o ? `${o} tokens out` : "Token count not reported";
  return count(d.token_limit) ? `${used} (limit ${count(d.token_limit)} out)` : used;
}

// What to say in place of a reply that is not there.
function noReply(d) {
  if (d.unsaved) return "The reply was not saved with this run.";
  if (d.agent === "scripted") return "This agent is a script, not a model, so there is no reply.";
  return "No reply came back.";
}

function block(kind, title, text, cut, said) {
  const pre = el("pre", { tabindex: "0", role: "region", "aria-label": title }, text);
  const copy = el("button", { type: "button", class: "btn", "aria-label": `Copy the ${kind}` }, "Copy");
  copy.addEventListener("click", async () => {
    said.textContent = "";
    try {
      await navigator.clipboard.writeText(text);
      said.textContent = `${kind === "reply" ? "Reply" : "Code"} copied.`;
    } catch { // no clipboard on a plain http address, or no permission
      getSelection().selectAllChildren(pre);
      said.textContent = "Could not copy. The text is selected: copy it with Ctrl+C or Cmd+C.";
    }
  });
  return [el("header", {}, el("h3", {}, title), copy), pre, cut && el("p", { class: "muted" }, `Only the first ${count(text.length)} characters were kept.`)];
}

// robocoder itself gave up before a model was called, so there is no reply, stop reason or token count to show.
function neverCalled(d, said) {
  const { headline, fix } = d.before_model;
  return [
    el("p", { class: "mo-stop" }, "robocoder stopped before calling the model."),
    el("section", {}, el("h3", {}, "Why it stopped"), el("p", { class: "mo-why" }, str(headline) ?? "No reason was recorded.")),
    el("section", {}, el("h3", {}, "What to do"), el("p", { class: "mo-fix" }, str(fix) ?? "Check the setup of the agent."), sandboxActions(fix, said)),
  ];
}

function content(d, said) {
  if (d.before_model && typeof d.before_model === "object") return neverCalled(d, said);
  const reply = typeof d.reply === "string" ? d.reply : null;
  const code = str(d.code);
  const model = str(d.reported_model) ?? (d.model === "default" ? null : str(d.model));
  return [
    el("p", { class: "mo-stop" }, str(d.stop_text) ?? noReply(d)),
    el("p", { class: "mo-facts" }, [str(d.agent), model].filter(Boolean).join(", "), el("br"), tokens(d)),
    el("section", { class: "mo-reply" }, ...(reply?.trim() ? block("reply", d.code_source === "file" ? "The agent's last message" : "What the model wrote", reply, d.reply_truncated === true, said)
      : [el("h3", {}, "What the model wrote"), el("p", {}, reply == null ? noReply(d) : "The reply had no text.")])),
    el("section", { class: "mo-code" }, ...(code ? block("code", d.code_source === "reply" ? "The code taken from it (controller.py)" : "controller.py after this attempt", code, d.code_truncated === true, said)
      : [el("h3", {}, "Why there is no controller.py"), el("p", { class: "mo-why" }, sentence(str(d.failure)) ?? "No reason was recorded.")])),
  ];
}

// source: {attempt, url} of a live run, or {attempt, data} of a saved one. back: a selector of the button that opened it, for when
// a live run has drawn its page again meanwhile.
export function openModelOutput(source, opener, back) {
  const said = el("p", { class: "mo-said muted", role: "status" });
  const close = el("button", { type: "button", class: "btn", autofocus: true }, "Close");
  const body = el("div", { class: "mo-body" }, el("p", { class: "muted" }, "Loading…"));
  const dialog = el("dialog", { class: "model-output", "aria-labelledby": "mo-title" },
    el("header", { class: "mo-head" }, el("h2", { id: "mo-title" }, `Model output, attempt ${source.attempt}`), close), body, said);
  const leave = () => dialog.close();
  close.addEventListener("click", leave);
  dialog.addEventListener("click", (e) => { if (e.target === dialog) leave(); }); // the backdrop
  dialog.addEventListener("keydown", (e) => {
    if (e.key === "ArrowLeft" || e.key === "ArrowRight") e.stopPropagation(); // they switch attempts on the page behind
    if (e.key !== "Tab") return;
    const stops = [...dialog.querySelectorAll("button, pre, a[href]")];
    const [from, to] = e.shiftKey ? [stops[0], stops.at(-1)] : [stops.at(-1), stops[0]];
    if (document.activeElement === from) { e.preventDefault(); to.focus(); }
  });
  addEventListener("hashchange", leave);
  dialog.addEventListener("close", () => {
    removeEventListener("hashchange", leave);
    dialog.remove();
    (opener.isConnected ? opener : document.querySelector(back))?.focus();
  });
  document.body.append(dialog);
  dialog.showModal();
  if (source.data) { body.replaceChildren(...content(source.data, said)); return; }
  const failed = (text) => body.replaceChildren(el("p", { role: "alert" }, text));
  fetch(source.url).then(async (res) => {
    if (res.status === 404) return failed("This output is no longer on the server. Finished runs are kept for one hour, until the server stops.");
    if (!res.ok) throw new Error(String(res.status));
    body.replaceChildren(...content(await res.json(), said));
  }).catch(() => failed("The model output could not be loaded. Check that robocoder serve is still running, then open it again."));
}
