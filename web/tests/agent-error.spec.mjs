// A failed agent call says why in plain words: live (against `robocoder serve` with a provider that refuses every call) and in saved rows.
import { test, expect } from "@playwright/test";
import { spawn } from "node:child_process";
import { resolve } from "node:path";

const python = process.env.ROBOCODER_PYTHON || "python3";
const helper = resolve(import.meta.dirname, "support", "scripted_serve.py");
const KEY = "sk-ant-test-0123456789abcdefghij";
const shots = process.env.SHOT_DIR; // set by hand to keep screenshots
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

// Joseph's run: http-anthropic, model haiku, arm_reach and pick_place.
async function josephsRun(page, origin) {
  const viewer = `${origin}/web/index.html?data=${encodeURIComponent("/web/fixtures/workbench.json")}`;
  await page.goto(viewer);
  await page.evaluate(async (key) => {
    const { csrf } = await (await fetch("/api/session")).json();
    const r = await (await fetch("/api/runs", { method: "POST", headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf, "X-Api-Key": key },
      body: JSON.stringify({ tasks: ["arm_reach", "pick_place"], trials: 1, provider: "anthropic", model: "haiku", max_attempts: 5 }) })).json();
    sessionStorage.setItem("robocoder.live", JSON.stringify([{ id: r.run_id, token: r.cancel_token }]));
  }, KEY);
  await page.goto(`${viewer}&r=1#/run/live`);
  await expect(page.locator("#runcard .line")).toContainText("solved 0 of 2 trials", { timeout: 60000 });
}

const CASES = [
  { mode: "badmodel", headline: 'Anthropic does not know the model "haiku".', fix: "claude-haiku-5-5", short: "the model name is not known", raw: "model: haiku" },
  { mode: "badkey", headline: "Anthropic did not accept the API key.", fix: "ANTHROPIC_API_KEY", short: "the agent couldn't authenticate", raw: "invalid x-api-key" },
];
for (const width of [1280, 390]) for (const c of CASES) {
  test(`${c.mode} at ${width}px: headline, what to do, details, and a reason next to "stopped early"`, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    const { proc, origin } = await start(c.mode);
    try {
      await josephsRun(page, origin);
      if (shots) await page.screenshot({ path: `${shots}/${c.mode}-${width}.png`, fullPage: true });
      const box = page.locator("#result .callout");
      await expect(box.locator("strong")).toHaveText(c.headline);
      await expect(box.locator(".fix")).toContainText(c.fix);
      await expect(page.locator("#strip .trial-name")).toHaveText([`arm_reach: stopped early: ${c.short}`, `pick_place: stopped early: ${c.short}`]);
      // the code and the raw error are in the details only, which open by keyboard
      await expect(box.locator("details pre")).toBeHidden();
      await expect(box.getByText("agent_failed")).toBeHidden();
      await box.locator("summary").focus();
      await page.keyboard.press("Enter");
      await expect(box.locator("details pre")).toContainText(c.raw);
      await expect(box.locator("details pre")).toContainText("agent_failed");
      expect(await page.content()).not.toContain(KEY);
      await noSideScroll(page);
      if (shots) await page.screenshot({ path: `${shots}/${c.mode}-${width}-details.png`, fullPage: true });
    } finally { proc.kill(); }
  });
}

// ---- saved rows
const cause = { kind: "auth", headline: "claude is not logged in.", fix: "Run claude in a terminal and log in.", short: "the agent couldn't authenticate", detail: "exit code 1\nNot logged in" };
const row = (err) => ({ run_id: "r1", agent: "claude", model: "default", task: "arm_reach", solved: false, attempts_used: 0, stopped_reason: "agent_error", started_at: "2026-12-28T00:00:00Z",
  attempts: [], agent_errors: [{ attempt: 1, reason: "agent_failed", message: "agent call failed: Not logged in", agent_seconds: 1, ...err }] });
async function saved(page, err, over = {}) {
  const errs = [];
  page.on("pageerror", (e) => errs.push(String(e)));
  await page.route("**/web/fixtures/agent-error.json", (r) => r.fulfill({ json: [{ ...row(err), ...over }] }));
  await page.goto(`/web/index.html?data=${encodeURIComponent("/web/fixtures/agent-error.json")}#/run/r1`);
  await expect(page.locator("#agent-error")).toBeVisible();
  return errs;
}

test("a saved row with a cause shows it, also in the run list", async ({ page }) => {
  const errs = await saved(page, { cause });
  await expect(page.locator("#agent-error strong")).toHaveText(cause.headline);
  await expect(page.locator("#agent-error .fix")).toHaveText(cause.fix);
  await page.locator("#agent-error summary").click();
  await expect(page.locator("#agent-error pre")).toContainText("exit code 1");
  await expect(page.locator("#runlist a[aria-current=true] .sub")).toHaveText("claude, stopped early: the agent couldn't authenticate");
  await expect(page.locator("#agent-error a", { hasText: "Resume run" })).toBeVisible();
  expect(errs).toEqual([]);
});

for (const [name, err] of [["without a cause", {}], ["with a malformed cause", { cause: { headline: 5 } }]]) {
  test(`an old row ${name} still shows its message`, async ({ page }) => {
    const errs = await saved(page, err);
    await expect(page.locator("#agent-error strong")).toHaveText("The agent stopped: agent crash. This is not a controller failure.");
    await expect(page.locator("#agent-error")).toContainText("agent call failed: Not logged in");
    await expect(page.locator("#runlist a[aria-current=true] .sub")).toHaveText("claude, stopped early");
    await expect(page.locator("#agent-error")).not.toContainText(/undefined|null/);
    expect(errs).toEqual([]);
  });
}

test("a saved run that Stop ended does not blame an earlier agent error it recovered from", async ({ page }) => {
  await saved(page, { cause }, { stopped_reason: "cancelled" });
  await expect(page.locator("#agent-error")).not.toContainText(cause.headline);
  await expect(page.locator("#runlist a[aria-current=true] .sub")).not.toContainText("authenticate");
});

test("a saved row shows how far a timed-out call got, and one that waited for a limit to reset renders", async ({ page }) => {
  const late = { kind: "timeout", headline: "The agent did not finish within its time limit of 600 s.", fix: "Pick a faster model.", short: "the agent ran out of time",
    detail: "(call timed out)\nLast output after 412.3 s: tool edit_file (active). Until then: 2 model turns, 2 tool calls, 50 output tokens (40 thinking)." };
  const errs = await saved(page, { cause: late, progress: { events: 6, last_event: "tool edit_file (active)", last_event_s: 412.3 } },
    { quota_waits: [{ before_attempt: 1, reason: "pool_low", waited_s: 3195, resets_at: "2026-12-28T01:00:00+00:00", detail: "Gemini Models: Five Hour Limit Remaining 2%" }] });
  await page.locator("#agent-error summary").click();
  await expect(page.locator("#agent-error pre")).toContainText("Last output after 412.3 s: tool edit_file (active)");
  await expect(page.locator("#agent-error")).not.toContainText(/undefined|null/);
  expect(errs).toEqual([]);
});
