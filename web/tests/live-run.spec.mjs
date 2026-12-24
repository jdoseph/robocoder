import { test, expect } from "@playwright/test";
import { spawn } from "node:child_process";
import { resolve } from "node:path";

// Drives the New run form against `robocoder serve` with a scripted LLM transport (tests/support/scripted_serve.py).
const python = process.env.ROBOCODER_PYTHON || "python3";
const helper = resolve(import.meta.dirname, "support", "scripted_serve.py");
test.use({ viewport: { width: 1440, height: 900 } });
test.describe.configure({ mode: "serial" });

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
const KEY = "sk-ant-test-0123456789abcdefghij";
const fill = async (page, attempts) => {
  await page.locator("#nr-task").selectOption("cartpole_balance");
  await page.locator("#nr-provider").selectOption("anthropic");
  await page.locator("#nr-model").fill("claude-test-1");
  await page.locator("#nr-attempts").fill(String(attempts));
  await page.locator("#nr-key").fill(KEY);
};
const newRun = (origin) => `${origin}/web/index.html?data=${encodeURIComponent("/web/fixtures/workbench.json")}#/new`;

test("New run form starts a served run, tiles follow the SSE events, run ends solved, key is not kept", async ({ page }) => {
  const { proc, origin } = await start("solve");
  try {
    const errs = [];
    page.on("pageerror", (e) => errs.push(String(e)));
    let posted = null;
    page.on("request", (r) => { if (r.method() === "POST" && r.url().endsWith("/api/runs")) posted = { headers: r.headers(), body: r.postData() }; });
    await page.goto(newRun(origin));
    await fill(page, 3);
    await page.locator("#nr-start").click();
    await expect(page).toHaveURL(/#\/run\/live/);
    await expect(page.locator("#live")).toBeVisible();
    await expect(page.locator("#runcard h1")).toHaveText("cartpole_balance");
    await expect(page.locator("#strip li")).toHaveCount(3);
    await expect(page.locator("#runlist a[aria-current=true] .sub")).toContainText("attempt");
    // attempt 1 (bad controller) fails, attempt 2 (reference) passes
    await expect(page.locator("#strip a[aria-label^='Attempt 1, failed']")).toBeVisible({ timeout: 60000 });
    await expect(page.locator("#runcard .line")).toContainText("solved the task on attempt 2", { timeout: 90000 });
    await expect(page.locator("#strip a[aria-label^='Attempt 2, passed']")).toBeVisible();
    await expect(page.locator("#live")).toHaveCount(0);
    // the key travelled in the header only, and is not in the body or the page
    expect(posted.headers["x-api-key"]).toBe(KEY);
    expect(posted.body).not.toContain(KEY);
    expect(await page.content()).not.toContain(KEY);
    expect(await page.evaluate(() => JSON.stringify([...Object.entries(localStorage), ...Object.entries(sessionStorage)]))).not.toContain(KEY);
    expect(errs).toEqual([]);
  } finally { proc.kill(); }
});

test("Stop cancels a live run", async ({ page }) => {
  const { proc, origin } = await start("slow");
  try {
    await page.goto(newRun(origin));
    await fill(page, 5);
    await page.locator("#nr-start").click();
    await expect(page.locator("#btn-stop")).toBeVisible();
    await page.locator("#btn-stop").click();
    await expect(page.locator("#runcard .line")).toContainText("was stopped", { timeout: 90000 });
    await expect(page.locator("#live")).toHaveCount(0);
  } finally { proc.kill(); }
});

test("reloading during a live run re-attaches to it and Stop still works", async ({ page }) => {
  const { proc, origin } = await start("slow");
  try {
    await page.goto(newRun(origin));
    await fill(page, 5);
    await page.locator("#nr-start").click();
    await expect(page.locator("#strip a[aria-label^='Attempt 1, failed']")).toBeVisible({ timeout: 60000 });
    await page.reload();
    await expect(page.locator("#live")).toBeVisible({ timeout: 15000 });
    await expect(page.locator("#runcard h1")).toHaveText("cartpole_balance");
    await expect(page.locator("#strip a[aria-label^='Attempt 1, failed']")).toBeVisible(); // replayed from the event buffer
    await expect(page.locator("#runlist a[aria-current=true]")).toContainText("cartpole_balance");
    await page.locator("#btn-stop").click();
    await expect(page.locator("#runcard .line")).toContainText("was stopped", { timeout: 90000 });
  } finally { proc.kill(); }
});

test("a reload in a tab that did not start the run does not claim it (no Stop token)", async ({ page, context }) => {
  const { proc, origin } = await start("slow");
  try {
    await page.goto(newRun(origin));
    await fill(page, 5);
    await page.locator("#nr-start").click();
    await expect(page.locator("#btn-stop")).toBeVisible();
    const other = await context.newPage(); // new tab: no sessionStorage from the first one
    await other.goto(`${origin}/web/index.html?data=${encodeURIComponent("/web/fixtures/workbench.json")}#/`);
    await expect(other.locator("#runcard")).toBeVisible();
    await expect(other.locator("#live")).toHaveCount(0);
    await page.locator("#btn-stop").click();
    await expect(page.locator("#runcard .line")).toContainText("was stopped", { timeout: 90000 });
  } finally { proc.kill(); }
});

test("a full queue (1 running, 5 waiting) is named in the form error, and the form can be sent again", async ({ page }) => {
  const { proc, origin } = await start("slow");
  try {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto(newRun(origin));
    await fill(page, 8);
    const starts = await page.evaluate(async (key) => {
      const { csrf } = await (await fetch("/api/session")).json();
      const out = [];
      for (let i = 0; i < 6; i++) {
        const r = await fetch("/api/runs", { method: "POST", headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf, "X-Api-Key": key }, body: JSON.stringify({ task_id: "cartpole_balance", provider: "anthropic", model: "claude-test-1", max_attempts: 8 }) });
        out.push(r.ok);
      }
      return out;
    }, KEY);
    expect(starts).toEqual(Array(6).fill(true));
    await page.locator("#nr-key").press("Enter");
    await expect(page.locator("#newrun-form [role=alert]")).toHaveText("The run queue is full. Wait for a run to finish or stop one, then try again.");
    await expect(page).toHaveURL(/#\/new$/);
    await expect(page.locator("#nr-start")).toBeEnabled();
    expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
  } finally { proc.kill(); }
});
