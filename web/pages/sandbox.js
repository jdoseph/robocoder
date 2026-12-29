// What to do when robocoder could not start an agent, for the "Model output" dialog and the New run form. The link and the command are
// fixed here: a saved run can come from someone else, so nothing in it becomes a link or something to paste into a terminal.
import { el } from "./ui.js";

const GUIDE = "https://github.com/jdoseph/robocoder#agent-sandbox";
const INSTALL = "sudo apt install bubblewrap";

// said: the role="status" element that reports the copy
export function sandboxActions(fix, said) {
  const row = el("p", { class: "sb-actions" });
  if (said && String(fix).includes(INSTALL)) {
    const copy = el("button", { type: "button", class: "btn" }, "Copy the install command");
    copy.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(INSTALL);
        said.textContent = "Command copied.";
      } catch { // no clipboard on a plain http address, or no permission
        said.textContent = `Could not copy. The command is: ${INSTALL}`;
      }
    });
    row.append(copy);
  }
  row.append(el("a", { class: "btn", href: GUIDE, target: "_blank", rel: "noopener noreferrer" }, "Open the setup guide"));
  return row;
}

// The line of the New run form for a CLI agent, from `sandbox` of GET /api/session; empty when the server sends none.
export function sandboxStatus(s) {
  if (typeof s?.ready !== "boolean") return [];
  if (s.ready) return [el("p", {}, `Sandbox: ready (${s.name})`)];
  const why = String(s.problem ?? "");
  return [el("p", {}, el("strong", {}, "Sandbox: not available"), `. The agent cannot start${why && `: ${why}`}.`), el("p", {}, String(s.fix ?? "")), sandboxActions(s.fix)];
}
