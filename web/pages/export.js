// "Export to LeRobot" on the run viewer (#/details/run/<id>): the web side of `robocoder export-lerobot`.
import { el, statusLine } from "./ui.js";
import { sessionInfo } from "../workbench.js";

const TASKS = ["so101_reach"]; // SUPPORTED_TASKS in robocoder/export_lerobot.py; the server checks again

async function requestExport(runId) {
  const sess = await sessionInfo();
  if (!sess) throw new Error("this page is read-only; exporting needs robocoder serve on this computer");
  if (sess.capabilities?.loopback === false) throw new Error("not available with --allow-non-loopback, because it runs saved controller code");
  const res = await fetch("/api/export/lerobot", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-CSRF-Token": sess.csrf },
    body: JSON.stringify({ run_id: runId }),
  });
  if (!res.ok) {
    const reply = await res.json().catch(() => null);
    throw new Error(reply && typeof reply.error === "string" ? reply.error : `server answered ${res.status}`);
  }
  const name = /filename="([^"]+)"/.exec(res.headers.get("Content-Disposition") || "")?.[1] || "lerobot.zip";
  return { name, blob: await res.blob() };
}

function save({ name, blob }) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
}

export function mountExport(box, run) {
  if (!TASKS.includes(run.task) || !run.attempts.length) return;
  const btn = el("button", { type: "button", class: "btn", id: "export-lerobot", "aria-describedby": "export-lerobot-hint" }, "Export to LeRobot");
  const status = statusLine({ id: "export-lerobot-status" });
  btn.addEventListener("click", async () => {
    if (btn.getAttribute("aria-disabled") === "true") return;
    btn.setAttribute("aria-disabled", "true"); // not `disabled`: that would drop keyboard focus
    status.setStatus("Exporting: simulating the episodes…", { kind: "running" });
    try {
      const file = await requestExport(run.run_id);
      save(file);
      status.setStatus(`Downloaded ${file.name}`, { kind: "ok" });
    } catch (e) {
      status.setStatus(`Export failed: ${e.message}`, { kind: "error" });
    } finally {
      btn.removeAttribute("aria-disabled");
    }
  });
  box.append(btn, el("p", { id: "export-lerobot-hint", class: "muted" },
    "Re-runs the last attempt's controller in simulation on seeds 0-2 and downloads the episodes, failed ones included, as a LeRobot dataset (.zip)."), status);
}
