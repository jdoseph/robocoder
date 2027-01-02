// New run form (#/new): the cards of the coding CLIs, for each state that GET /api/cli-agents reports.
import { test, expect } from "@playwright/test";

const row = (id, name, state, status, more = {}) => ({ id, name, state, status, version: null, can_login: false, signing_in: false, login_command: null, login_hint: null, install_command: `install ${id}`, ...more });
const READY = row("claude", "Claude Code", "ready", "signed in, ready", { version: "2.1.357" });
const OUT = row("codex", "Codex", "signed_out", "installed, not signed in", { can_login: true, login_command: "codex login" });
const TERMINAL = row("gemini", "Gemini CLI", "signed_out", "installed, not signed in", { login_command: "gemini", login_hint: "Then choose Sign in with Google." });
const MISSING = row("agy", "Antigravity CLI", "not_installed", "not installed", { install_command: "curl -fsSL https://antigravity.google/cli/install.sh | bash" });
const MODELS = { anthropic: [{ id: "ant-one", label: "Ant One" }], claude: [{ id: "default", label: "Set in Claude Code" }], codex: [{ id: "default", label: "Set in Codex" }], grok: [{ id: "grok-4.7", label: "Grok 4.7" }, { id: "grok-4.5", label: "Grok 4.5" }] };

async function open(page, agents, { hash = "#/new", sandbox = { ready: true, name: "macOS sandbox", problem: "", fix: "" }, status = 200 } = {}) {
  const api = { agents, sent: [], posts: [], errs: [], login: () => {} };
  page.on("pageerror", (e) => api.errs.push(String(e)));
  await page.route("**/api/session", (r) => r.fulfill({ json: { csrf: "c", tasks: ["arm_reach"], providers: ["anthropic"], models: MODELS, capabilities: { cli_agents: true, bwrap: false }, sandbox } }));
  await page.route("**/api/cli-agents", (r) => r.fulfill({ status, json: { agents: api.agents } }));
  await page.route("**/api/cli-agents/**", (r) => {
    const q = r.request();
    api.posts.push([new URL(q.url()).pathname, q.headers()["x-csrf-token"], q.postData()]);
    if (q.url().endsWith("/refresh")) return r.fulfill({ json: { agents: api.agents } });
    api.login();
    return r.fulfill({ status: 202, json: { agents: api.agents } });
  });
  await page.route("**/api/runs", (r) => { api.sent.push([r.request().postDataJSON(), r.request().headers()["x-api-key"]]); return r.fulfill({ status: 202, json: { run_id: "a".repeat(48), cancel_token: "tok" } }); });
  await page.route("**/api/runs/*/events", (r) => r.fulfill({ contentType: "text/event-stream", body: 'id: 1\nevent: run_finished\ndata: {"solved": false, "attempts_used": 0, "stopped_reason": "cancelled"}\n\n' }));
  await page.goto(`/web/index.html?data=${encodeURIComponent("/web/fixtures/workbench.json")}${hash}`);
  await expect(page.locator("#newrun-form")).toBeVisible();
  return api;
}
const who = (page) => page.getByRole("group", { name: "Who writes the code" });
const radio = (page, name) => who(page).getByRole("radio", { name });
const card = (page, id) => page.locator(`#who-${id}`);
const noSideScroll = async (page) => expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);

for (const width of [1440, 390]) {
  test(`${width}px: each state in plain words; a ready CLI is chosen by keyboard and runs without a key`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    const api = await open(page, [READY, OUT, TERMINAL, MISSING]);
    await expect(card(page, "claude")).toContainText("Claude Code: signed in, ready");
    await expect(card(page, "codex")).toContainText("Codex: installed, not signed in");
    await expect(card(page, "gemini")).toContainText("Gemini CLI: installed, not signed in");
    await expect(radio(page, /^Codex/)).toBeDisabled();
    await expect(radio(page, /API provider/)).toBeChecked();
    await expect(page.locator("#nr-agent")).toBeHidden(); // the cards take its place
    await who(page).getByText("Not installed: Antigravity CLI").click();
    await expect(card(page, "agy")).toContainText("Antigravity CLI: not installed");
    await expect(card(page, "agy").locator("code")).toHaveText("curl -fsSL https://antigravity.google/cli/install.sh | bash");
    await noSideScroll(page);
    for (const b of await who(page).getByRole("button").all()) expect((await b.boundingBox()).height).toBeGreaterThanOrEqual(44);
    await radio(page, /API provider/).focus();
    await page.keyboard.press("ArrowDown");
    await expect(radio(page, /^Claude Code/)).toBeChecked();
    await expect(page.getByLabel("Provider", { exact: true })).toBeHidden(); // neither is used by a CLI
    await expect(page.locator("#nr-key")).toBeHidden();
    await expect(page.getByLabel("Model", { exact: true }).locator("option").first()).toHaveText("Set in Claude Code (default)");
    await page.getByRole("button", { name: "Start run" }).click();
    await expect(page).toHaveURL(/#\/run\/live$/);
    expect(api.sent).toEqual([[{ task_id: "arm_reach", agent: "claude", max_attempts: 5 }, undefined]]);
    expect(api.errs).toEqual([]);
  });
}

test("Grok Build is a card like the others and its run names a model", async ({ page }) => {
  const GROK = row("grok", "Grok Build", "signed_out", "installed, not signed in", { login_command: "grok login" });
  const api = await open(page, [GROK]);
  await expect(card(page, "grok").locator("code")).toHaveText("grok login");
  api.agents = [{ ...GROK, state: "ready", status: "signed in, ready" }];
  await page.getByRole("button", { name: "Check again" }).click();
  await radio(page, /^Grok Build/).check();
  await expect(page.getByLabel("Model", { exact: true }).locator("option")).toHaveText(["Grok 4.7 (default)", "Grok 4.5", "Another model"]);
  await page.getByRole("button", { name: "Start run" }).click();
  await expect(page).toHaveURL(/#\/run\/live$/);
  expect(api.sent).toEqual([[{ task_id: "arm_reach", agent: "grok", model: "grok-4.7", max_attempts: 5 }, undefined]]);
  expect(api.errs).toEqual([]);
});

test("Sign in starts the login on the server and the card turns ready by itself", async ({ page }) => {
  const api = await open(page, [OUT]);
  api.login = () => { api.agents = [{ ...OUT, signing_in: true }]; };
  await card(page, "codex").getByRole("button", { name: "Sign in to Codex" }).click();
  await expect(card(page, "codex")).toContainText("Finish signing in in the browser window that opens");
  await expect(card(page, "codex").locator("code")).toHaveText("codex login"); // the way out if no window opens
  api.agents = [row("codex", "Codex", "ready", "signed in, ready")];
  await expect(card(page, "codex")).toContainText("Codex: signed in, ready", { timeout: 8000 });
  await expect(radio(page, /^Codex/)).toBeEnabled();
  await expect(who(page).getByRole("status")).toContainText("Codex: signed in, ready");
  expect(api.posts).toEqual([["/api/cli-agents/codex/login", "c", "{}"]]);
});

test("a login that ends without signing in points to the command", async ({ page }) => {
  const api = await open(page, [OUT]);
  api.login = () => { api.agents = [{ ...OUT, signing_in: true }]; };
  await card(page, "codex").getByRole("button", { name: "Sign in to Codex" }).click();
  api.agents = [OUT];
  await expect(who(page).getByRole("status")).toContainText("did not finish", { timeout: 8000 });
  await expect(card(page, "codex").getByRole("button", { name: "Sign in to Codex" })).toBeVisible();
});

test("a CLI that only signs in in a terminal shows its command, with a copy button", async ({ page, context }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await open(page, [TERMINAL]);
  await expect(card(page, "gemini").getByRole("button", { name: /Sign in/ })).toHaveCount(0);
  await expect(card(page, "gemini")).toContainText("Then choose Sign in with Google.");
  await card(page, "gemini").getByRole("button", { name: "Copy the command for Gemini CLI" }).click();
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe("gemini");
  await expect(who(page).getByRole("status")).toContainText("Copied");
});

test("Check again finds a CLI installed meanwhile, says so and keeps the focus", async ({ page }) => {
  const api = await open(page, [MISSING]);
  await who(page).getByText("Not installed: Antigravity CLI").click();
  api.agents = [row("agy", "Antigravity CLI", "ready", "signed in, ready")];
  await who(page).getByRole("button", { name: "Check again" }).click();
  await expect(card(page, "agy")).toContainText("Antigravity CLI: signed in, ready");
  await expect(who(page).getByRole("status")).toContainText("Ready: Antigravity CLI.");
  await expect(who(page).getByRole("button", { name: "Check again" })).toBeFocused();
  expect(api.posts).toEqual([["/api/cli-agents/refresh", "c", "{}"]]);
});

test("the address picks a ready CLI, and not one that cannot run", async ({ page }) => {
  await open(page, [READY, OUT], { hash: "#/new?agent=claude" });
  await expect(radio(page, /^Claude Code/)).toBeChecked();
  await page.goto("about:blank");
  await open(page, [READY, OUT], { hash: "#/new?agent=codex" });
  await expect(radio(page, /API provider/)).toBeChecked();
  await expect(page.locator("#nr-key")).toBeEnabled();
});

test("the cards say whether the sandbox is ready, on a Mac without a word about bubblewrap", async ({ page }) => {
  await open(page, [READY]);
  await expect(who(page).locator("#nr-sandbox")).toHaveText("Sandbox: ready (macOS sandbox)");
  await expect(who(page)).not.toContainText("bubblewrap");
  await radio(page, /^Claude Code/).check();
  await radio(page, /API provider/).check();
  await expect(who(page).locator("#nr-sandbox")).toBeVisible(); // it is about every card
});

for (const width of [1440, 390]) {
  test(`without a sandbox the cards say so and how to fix it, at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await open(page, [READY], { sandbox: { ready: false, name: "bubblewrap", problem: "bubblewrap, which isolates it, is not installed",
      fix: "Install bubblewrap (on Debian or Ubuntu: sudo apt install bubblewrap), then restart robocoder." } });
    await expect(who(page).locator("#nr-sandbox")).toContainText("Sandbox: not available");
    await expect(who(page).locator("#nr-sandbox")).toContainText("sudo apt install bubblewrap");
    await expect(who(page).getByRole("link", { name: "Open the setup guide" })).toBeVisible();
    await noSideScroll(page);
    if (process.env.SHOT_DIR) await page.screenshot({ path: `${process.env.SHOT_DIR}/cards-${width}.png`, fullPage: true });
  });
}

test("an answer that fails leaves the Agent list in Advanced", async ({ page }) => {
  await open(page, [], { status: 500 });
  await page.locator("#nr-advanced > summary").click();
  await expect(page.locator("#nr-agent")).toBeVisible();
  await expect(who(page)).toHaveCount(0);
});

test("a refused sign-in shows the server's reason", async ({ page }) => {
  await open(page, [OUT]);
  await page.route("**/api/cli-agents/codex/login", (r) => r.fulfill({ status: 409, json: { error: "The sign-in is already open. Finish it in the browser." } }));
  await card(page, "codex").getByRole("button", { name: "Sign in to Codex" }).click();
  await expect(who(page).getByRole("status")).toHaveText("The sign-in is already open. Finish it in the browser.");
});
