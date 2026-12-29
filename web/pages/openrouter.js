// The Connect OpenRouter card on the New run form (robocoder/openrouter.py). The page only learns whether a key is stored, never the key.
import { NO_ANSWER } from "./session.js";

const AUTH = "https://openrouter.ai/auth?"; // AUTH_URL in robocoder/openrouter.py: the only address that Connect opens
const OUTCOMES = { // what the callback says, as one word in the address
  connected: ["status", "OpenRouter is connected. Choose a model and start the run."],
  cancelled: ["alert", "OpenRouter was not connected. You can try again."],
  failed: ["alert", "Connecting OpenRouter did not finish, so no key was saved. Try again."],
  not_saved: ["alert", "OpenRouter answered, but the key could not be saved on this computer. Unlock your keychain, or without one check that your config folder can be written, then try again."],
};

const halves = (chain) => `in two halves: one in ${chain}, one in a file only you can read. One half alone is useless`;
const KEPT_IN = { macos_keychain: halves("your macOS Keychain"), secret_service: halves("your system keyring"), file: "in a file in your config folder that only you can read" };

// post(path): POST {} with the CSRF token, gives the reply or throws a text for the page. changed(): the card changed the state or the provider.
export function openrouterCard({ el, info, outcome, post, leave, use, changed }) {
  let connected = info.connected === true, keptIn = info.kept_in, busy = false, chosen = false;
  const title = el("p", { class: "conn-title", id: "or-title" });
  const text = el("p", { class: "hint" });
  const status = el("p", { class: "conn-note", role: "status", hidden: "" });
  const alert = el("p", { class: "err", role: "alert" }); // in the page only while it has a text, so the form never holds two
  const button = (label, cls, onClick) => {
    const b = el("button", { type: "button", class: cls }, label);
    b.addEventListener("click", async () => {
      if (busy) return; // not `disabled`, which would drop keyboard focus
      busy = true;
      say("status", "");
      try { await onClick(); } catch (ex) { say("alert", ex.message || NO_ANSWER); }
      busy = false;
    });
    return b;
  };
  const say = (kind, words) => {
    status.textContent = kind === "status" ? words : "";
    status.hidden = !status.textContent;
    alert.textContent = words;
    if (kind === "alert") status.after(alert);
    else alert.remove();
  };
  const connect = button("Connect OpenRouter", "btn primary", async () => {
    connect.textContent = "Opening OpenRouter…";
    try {
      const { auth_url: url } = await post("/api/openrouter/connect");
      if (typeof url !== "string" || !url.startsWith(AUTH)) throw new Error("OpenRouter could not be opened. Reload this page, then try again.");
      leave();
      location.assign(url);
    } finally { connect.textContent = "Connect OpenRouter"; }
  });
  const pick = button("Use OpenRouter", "btn", async () => use());
  const disconnect = button("Disconnect", "linkbtn", async () => {
    await post("/api/openrouter/disconnect");
    connected = false;
    show();
    connect.focus();
    say("status", "Disconnected. The key is deleted from this computer. To revoke it as well, remove it under Keys on openrouter.ai.");
    changed();
  });
  const actions = el("div", { class: "conn-actions" });
  const node = el("div", { class: "conn-card", id: "nr-openrouter", role: "group", "aria-label": "OpenRouter" }, title, text, status, actions);
  const show = () => {
    node.dataset.state = connected ? "ready" : "off";
    title.textContent = connected ? "OpenRouter connected" : "OpenRouter";
    text.textContent = connected ? `Runs with OpenRouter need no key here. The key is kept ${Object.hasOwn(KEPT_IN, keptIn ?? "") ? KEPT_IN[keptIn] : "on this computer only"}.`
      : info.available ? "One account for Claude, GPT, Gemini, Grok, DeepSeek and more. Sign in once, no key to copy."
        : "Connecting an account works only on your own computer. This server was started with --allow-non-loopback, so enter a key below.";
    actions.replaceChildren(...(connected ? (chosen ? [disconnect] : [pick, disconnect]) : info.available ? [connect] : []));
    actions.hidden = !actions.children.length;
  };
  show();
  if (Object.hasOwn(OUTCOMES, outcome ?? "") && (outcome !== "connected" || connected)) say(...OUTCOMES[outcome]);
  return {
    node,
    get connected() { return connected; },
    update(state) { // chosen: OpenRouter is the provider now; connected, keptIn: the server says so after a restart
      if ((state.connected ?? connected) === connected && (state.keptIn ?? keptIn) === keptIn && state.chosen === chosen) return;
      const focused = node.contains(document.activeElement);
      connected = state.connected ?? connected;
      keptIn = state.keptIn ?? keptIn;
      chosen = state.chosen;
      show();
      if (focused && !node.contains(document.activeElement)) (connected ? disconnect : connect).focus();
    },
  };
}

// The models by maker, or null when the server has none to give.
export async function openrouterModels() {
  try {
    const res = await fetch("/api/openrouter/models", { signal: AbortSignal.timeout(15000) });
    const j = res.ok ? await res.json() : null;
    return Array.isArray(j?.groups) && j.groups.length ? j : null;
  } catch { return null; }
}
