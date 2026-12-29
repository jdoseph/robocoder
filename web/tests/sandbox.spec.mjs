// The sandbox of the agent CLIs: its status on the New run form, and what "Model output" says when robocoder stopped before a model was called.
import { test, expect } from "@playwright/test";
import { spawn } from "node:child_process";
import { resolve } from "node:path";

const python = process.env.ROBOCODER_PYTHON || "python3";
const helper = resolve(import.meta.dirname, "support", "scripted_serve.py");
const shots = process.env.SHOT_DIR; // set by hand to keep screenshots
const GUIDE = "https://github.com/jdoseph/robocoder#agent-sandbox";
const noSideScroll = async (page) => expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);

async function start(mode) {
  const proc = spawn(python, [helper, mode], { env: { ...process.env, PYTHONPATH: resolve(import.meta.dirname, "..", "..") }, stdio: ["ignore", "pipe", "pipe"] });
  const origin = await new Promise((ok, fail) => {
    let out = "";
    const timer = setTimeout(() => fail(new Error("scripted serve did not start: " + out)), 30000);
    proc.on("exit", (c) => fail(new Error("scripted serve exited " + c + ": " + out)));
    for (const s of [proc.stdout, proc.stderr]) s.on("data", (d) => { out += d; const m = out.match(/http:\/\/127\.0\.0\.1:\d+/); if (m) { clearTimeout(timer); ok(m[0]); } });
  });
  return { proc, origin };
}
const viewer = (origin, hash) => `${origin}/web/index.html?data=${encodeURIComponent("/web/fixtures/workbench.json")}${hash}`;

const CASES = [
  { mode: "nojail", why: "bubblewrap, which isolates it, is not installed", fix: "sudo apt install bubblewrap", copy: true },
  { mode: "nojail-mac", why: "the macOS sandbox (sandbox-exec) did not start", fix: "Terminal app", copy: false },
  { mode: "noagy", why: "agy command was not found", fix: "Install agy", copy: false },
];
for (const width of [1280, 390]) for (const c of CASES) {
  test(`${c.mode} at ${width}px: the dialog says that robocoder stopped, why, and what to do`, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    await page.addInitScript(() => { window.copied = []; Object.defineProperty(navigator, "clipboard", { value: { writeText: async (t) => { window.copied.push(t); } } }); });
    const { proc, origin } = await start(c.mode);
    try {
      await page.route("**/api/cli-agents", (r) => r.fulfill({ status: 500, json: {} })); // the cards let only an installed agy start; the list does not look
      await page.goto(viewer(origin, "#/new?agent=agy"));
      await page.getByRole("button", { name: "Start run" }).click();
      const button = page.locator("#btn-output");
      await expect(button).toBeVisible({ timeout: 60000 });
      await button.click();
      const dialog = page.getByRole("dialog", { name: /attempt 1/ });
      await expect(dialog.locator(".mo-stop")).toHaveText("robocoder stopped before calling the model.");
      await expect(dialog.locator(".mo-why")).toContainText(c.why);
      await expect(dialog.locator(".mo-fix")).toContainText(c.fix);
      await expect(dialog.getByRole("link", { name: "Open the setup guide" })).toHaveAttribute("href", GUIDE);
      await expect(dialog).not.toContainText(/What the model wrote|did not say why|Token count|controller\.py|--jail none/);
      const copy = dialog.getByRole("button", { name: "Copy the install command" });
      await expect(copy).toHaveCount(c.copy ? 1 : 0);
      if (c.copy) {
        await copy.click();
        await expect(dialog.getByRole("status")).toHaveText("Command copied.");
        expect(await page.evaluate(() => window.copied)).toEqual(["sudo apt install bubblewrap"]);
      }
      for (let i = 0; i < 5; i++) { // Tab stays in the dialog and reaches the link
        await page.keyboard.press("Tab");
        expect(await page.evaluate(() => Boolean(document.activeElement.closest("dialog")))).toBe(true);
      }
      await noSideScroll(page);
      if (shots) await page.screenshot({ path: `${shots}/${c.mode}-${width}.png` });
    } finally { proc.kill(); }
  });
}

async function openSaved(page, cause) {
  const row = { run_id: "r1", agent: "agy", model: "default", task: "arm_reach", solved: false, attempts_used: 0, stopped_reason: "agent_error", started_at: "2026-12-28T00:00:00Z",
    attempts: [], agent_errors: [{ attempt: 1, reason: "agent_failed", message: "agent call failed: refusing to run", cause }] };
  await page.route("**/web/fixtures/sandbox.json", (r) => r.fulfill({ json: [row] }));
  await page.goto(`/web/index.html?data=${encodeURIComponent("/web/fixtures/sandbox.json")}#/run/r1`);
  await page.locator("#agent-error summary").click();
  await page.locator("#agent-error").getByRole("button", { name: "Show the model output" }).click();
  return page.getByRole("dialog", { name: /attempt 1/ });
}
const cause = { kind: "no_jail", headline: "No sandbox.", fix: "Install one.", short: "no sandbox", detail: "raw" };

test("a saved run that never reached the model says so, also one from before this was recorded", async ({ page }) => {
  for (const c of [cause, { ...cause, kind: "network", stage: "before_model" }]) {
    const dialog = await openSaved(page, c);
    await expect(dialog.locator(".mo-stop")).toHaveText("robocoder stopped before calling the model.");
    await expect(dialog.locator(".mo-why")).toHaveText("No sandbox.");
    await expect(dialog.locator(".mo-fix")).toContainText("Install one.");
    await page.goto("about:blank");
  }
});

test("a call that failed at the provider keeps the usual dialog", async ({ page }) => {
  const dialog = await openSaved(page, { ...cause, kind: "network" });
  await expect(dialog.locator(".mo-reply")).toContainText("The reply was not saved with this run.");
  await expect(dialog).not.toContainText("stopped before calling");
});

// ---- the status on the form
async function form(page, sandbox, hash = "#/new") {
  await page.route("**/api/session", (r) => r.fulfill({ json: { csrf: "t", tasks: ["arm_reach"], providers: ["anthropic"], capabilities: { loopback: true }, models: {}, sandbox } }));
  await page.goto(viewer("", hash));
  await expect(page.locator("#newrun-form")).toBeVisible();
  return page.locator("#nr-sandbox");
}

for (const width of [1280, 390]) {
  test(`the form says before the start whether the agent's sandbox is ready, at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    const line = await form(page, { ready: true, name: "macOS sandbox", problem: "", fix: "" });
    await expect(line).toBeHidden(); // a model called with a key starts no agent program
    await page.locator("#nr-advanced > summary").click();
    await page.locator("#nr-agent").selectOption("agy");
    await expect(line).toHaveText("Sandbox: ready (macOS sandbox)");
    await page.locator("#nr-agent").selectOption("");
    await expect(line).toBeHidden();
  });

  test(`without a sandbox the form gives the fix, at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    const line = await form(page, { ready: false, name: "bubblewrap", problem: "bubblewrap, which isolates it, is not installed",
      fix: "Install bubblewrap (on Debian or Ubuntu: sudo apt install bubblewrap), then restart robocoder." }, "#/new?agent=claude");
    await expect(line).toContainText("Sandbox: not available");
    await expect(line).toContainText("sudo apt install bubblewrap");
    await expect(line).not.toContainText("--jail");
    await expect(line.getByRole("link", { name: "Open the setup guide" })).toHaveAttribute("href", GUIDE);
    await noSideScroll(page);
    if (shots) await page.screenshot({ path: `${shots}/form-${width}.png`, fullPage: true });
  });
}

test("a server that sends no sandbox status leaves the form as it was", async ({ page }) => {
  await expect(await form(page, undefined, "#/new?agent=claude")).toBeHidden();
});
