// "Who writes the code" on the New run form: the API provider and one card per coding CLI of this computer (robocoder/cliagents.py).
const POLL_MS = 2000; // while a sign-in is open in the browser

const CAN_RUN = new Set(["ready", "unknown"]);
const rowsOf = (j) => (Array.isArray(j?.agents) ? j.agents : null);

// The cards, or null when the server has none to give: then the Agent list in Advanced stays.
export async function cliRows() {
  try {
    const res = await fetch("/api/cli-agents", { signal: AbortSignal.timeout(45000) });
    const rows = res.ok ? rowsOf(await res.json()) : null;
    return rows?.length ? rows : null;
  } catch { return null; }
}

// chosen: the agent's id, "" for the provider. pick(id): the user chose another one. gone(): the page was left.
export function cliCards({ el, rows, chosen, bwrap, post, pick, gone }) {
  let busy = false, polling = false;
  const status = el("p", { class: "conn-note", role: "status" });
  const note = (text) => { status.textContent = text; };
  const button = (id, label, onClick, name) => {
    const b = el("button", { type: "button", class: "btn", id, ...(name ? { "aria-label": name } : {}) }, label);
    b.addEventListener("click", async () => {
      if (busy) return; // not `disabled`, which would drop keyboard focus
      busy = true;
      try { await onClick(b); } catch (ex) { note(ex.message); }
      busy = false;
    });
    return b;
  };
  // A one-line command with a Copy button.
  const command = (r, text) => el("div", { class: "who-command" }, el("code", { id: `who-${r.id}-command` }, text),
    button(`who-${r.id}-copy`, "Copy", async () => {
      try {
        await navigator.clipboard.writeText(text);
        note("Copied. Paste it into a terminal on this computer, then press Check again.");
      } catch {
        getSelection().selectAllChildren(document.getElementById(`who-${r.id}-command`));
        note("The browser did not allow copying. The command is selected: copy it with the keyboard.");
      }
    }, `Copy the command for ${r.name}`));
  const choice = (id, name, state, text, ...more) => {
    const radio = el("input", { type: "radio", name: "who", id: `who-${id || "provider"}-radio`, value: id, ...(CAN_RUN.has(state) ? {} : { disabled: "" }) });
    radio.checked = id === chosen;
    return el("div", { class: "conn-card who-card", id: `who-${id || "provider"}`, "data-state": state },
      el("label", {}, radio, el("span", {}, el("b", {}, name), text)), ...more);
  };
  const hint = (text) => el("p", { class: "hint" }, text);
  const card = (r) => {
    const more = [];
    if (r.state === "not_installed") more.push(hint("To install it, run this in a terminal:"), command(r, r.install_command));
    else if (r.signing_in) more.push(hint("Finish signing in in the browser window that opens. This card changes by itself. If no window opens, run this in a terminal:"), command(r, r.login_command));
    else if (r.state === "signed_out") {
      if (r.can_login) more.push(el("div", { class: "conn-actions" }, button(`who-${r.id}-login`, "Sign in", () => login(r), `Sign in to ${r.name}`)));
      else if (r.login_command) more.push(hint("To sign in, run this in a terminal:"), command(r, r.login_command));
      if (r.login_hint) more.push(hint(r.login_hint));
    } else if (r.state === "unknown" && r.login_command) more.push(hint("If a run says that it is not signed in, run this in a terminal:"), command(r, r.login_command));
    return choice(r.id, r.name, r.state, `: ${r.status}`, ...more);
  };
  const list = el("div", { class: "who-list" });
  const again = button("who-again", "Check again", async () => {
    note("Checking…");
    set(rowsOf(await post("/api/cli-agents/refresh")) ?? rows);
    const ready = rows.filter((r) => r.state === "ready").map((r) => r.name);
    note((ready.length ? `Ready: ${ready.join(", ")}.` : "No coding agent is ready yet.")
      + (rows.some((r) => r.state === "not_installed") ? " If one that you just installed is missing, start robocoder serve again from a new terminal." : ""));
  });
  const node = el("fieldset", { id: "nr-who" }, el("legend", {}, "Who writes the code"), list,
    bwrap ? null : hint("A coding agent runs only inside bubblewrap, which is missing or blocked on this computer. See If Claude Code or Antigravity does not start in the README."),
    el("div", { class: "conn-actions" }, again), status);

  const set = (next) => {
    rows = next;
    if (chosen && !rows.some((r) => r.id === chosen && CAN_RUN.has(r.state))) {
      chosen = "";
      pick("");
    }
    const had = list.contains(document.activeElement) ? document.activeElement.id : "";
    const open = list.querySelector("details")?.open;
    const missing = rows.filter((r) => r.state === "not_installed"), here = rows.filter((r) => !missing.includes(r));
    here.sort((a, b) => CAN_RUN.has(b.state) - CAN_RUN.has(a.state)); // sort() keeps the server's order otherwise
    list.replaceChildren(choice("", "An API provider", "ready", ", with your key or account"), ...here.map(card));
    if (missing.length) list.append(el("details", open ? { open: "" } : {}, el("summary", {}, `Not installed: ${missing.map((r) => r.name).join(", ")}`), ...missing.map(card)));
    if (had && document.activeElement?.id !== had) {
      const same = document.getElementById(had), radio = document.getElementById(had.replace(/^(who-[a-z]+)-.*/, "$1-radio"));
      (same ?? (radio && !radio.disabled ? radio : again)).focus();
    }
  };
  const login = async (r) => {
    set(rowsOf(await post(`/api/cli-agents/${r.id}/login`)) ?? rows);
    note(`${r.name}: opening the sign-in.`);
    poll();
  };
  const poll = async () => {
    if (polling) return;
    polling = true;
    let open = rows.filter((r) => r.signing_in);
    while (open.length) {
      await new Promise((ok) => setTimeout(ok, POLL_MS));
      if (gone()) return;
      const next = await cliRows();
      if (gone()) return;
      if (!next) continue; // no answer this time
      const done = open.map((o) => next.find((r) => r.id === o.id)).filter((r) => r && !r.signing_in);
      if (done.length) {
        set(next);
        note(done.map((r) => (r.state === "ready" ? `${r.name}: ${r.status}.` : `${r.name}: the sign-in did not finish. Try again, or run ${r.login_command} in a terminal.`)).join(" "));
      }
      open = next.filter((r) => r.signing_in);
    }
    polling = false;
  };
  list.addEventListener("change", (e) => {
    if (e.target.name !== "who") return;
    chosen = e.target.value;
    pick(chosen);
  });
  set(rows);
  poll(); // a sign-in may be open since before a reload
  return node;
}
