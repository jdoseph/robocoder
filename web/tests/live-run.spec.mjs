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
const fill = async (page, attempts, model = "claude-test-1") => {
  await page.locator("#nr-task").selectOption("cartpole_balance");
  await page.locator("#nr-provider").selectOption("anthropic");
  await page.locator("#nr-model").selectOption({ label: "Another model" });
  await page.locator("#nr-model-other").fill(model);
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

// Starts a run through the API (as another client would) and returns what is needed to cancel it.
const apiStart = (page) => page.evaluate(async (key) => {
  const { csrf } = await (await fetch("/api/session")).json();
  const r = await fetch("/api/runs", { method: "POST", headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf, "X-Api-Key": key }, body: JSON.stringify({ task_id: "cartpole_balance", provider: "anthropic", model: "claude-test-1", max_attempts: 8 }) });
  return { csrf, ...(await r.json()) };
}, KEY);
const apiCancel = (page, run) => page.evaluate(async (r) => (await fetch(`/api/runs/${r.run_id}/cancel`, { method: "POST", headers: { "Content-Type": "application/json", "X-CSRF-Token": r.csrf, "X-Cancel-Token": r.cancel_token }, body: "{}" })).status, run);

test("a second run reads queued, position 1, at 390px, and Stop works on it from the keyboard (#114)", async ({ page }) => {
  const { proc, origin } = await start("slow");
  try {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto(newRun(origin));
    await apiStart(page);
    await fill(page, 5);
    await page.locator("#nr-key").press("Enter");
    await expect(page.locator("#live [role=status]")).toContainText("Queued, position 1.");
    await expect(page.locator("#runcard .line")).toHaveText(/ is queued, position 1\.$/);
    const item = page.locator("#runlist a[aria-current=true]");
    await expect(item.locator(".sub")).toContainText("queued, position 1");
    await expect(item.locator("[role=img][aria-label=Queued]")).toHaveCount(1); // the list is a closed drawer at this width
    await expect(page.locator("#runcard")).not.toContainText(/is running|on attempt|is writing/);
    expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
    await page.locator("#btn-stop").focus();
    await page.keyboard.press("Enter");
    await expect(page.locator("#runcard .line")).toContainText("was stopped");
    await expect(page.locator("#live")).toHaveCount(0);
  } finally { proc.kill(); }
});

test("a queued run survives a reload, moves up live, then starts, keeping the status node and focus on Stop (#114)", async ({ page }) => {
  const { proc, origin } = await start("slow");
  try {
    await page.goto(newRun(origin));
    const first = await apiStart(page);
    const second = await apiStart(page);
    await fill(page, 5);
    await page.locator("#nr-start").click();
    const status = page.locator("#live [role=status]");
    await expect(status).toContainText("Queued, position 2.");
    await page.reload();
    await expect(status).toContainText("Queued, position 2.");
    // a live region is only announced when its text changes in place, so the node must be the same one throughout
    await status.evaluate((n) => { window.statusNode = n; });
    const same = () => status.evaluate((n) => n === window.statusNode);
    await page.locator("#btn-stop").focus();
    expect(await apiCancel(page, second)).toBe(204);
    await expect(status).toContainText("Queued, position 1.");
    await expect(page.locator("#runcard .line")).toHaveText(/ is queued, position 1\.$/);
    expect(await same()).toBe(true);
    await expect(page.locator("#btn-stop")).toBeFocused();
    expect(await apiCancel(page, first)).toBe(204);
    await expect(status).toContainText("Attempt 1 is running.", { timeout: 60000 });
    await expect(page.locator("#runcard .line")).toContainText("is on attempt 1 of 5");
    expect(await same()).toBe(true);
    await expect(page.locator("#btn-stop")).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(page.locator("#runcard .line")).toContainText("was stopped", { timeout: 90000 });
  } finally { proc.kill(); }
});

test("after Stop the unfinished attempt tile reads stopped, live and after a reload, at 390px", async ({ page }) => {
  const { proc, origin } = await start("slow");
  try {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto(newRun(origin));
    await fill(page, 5);
    await page.locator("#nr-key").press("Enter");
    await expect(page.locator("#strip a[aria-label^='Attempt 1, running']")).toBeVisible();
    await page.locator("#btn-stop").focus();
    await page.keyboard.press("Enter");
    const stopped = async () => {
      await expect(page.locator("#runcard .line")).toContainText("was stopped", { timeout: 90000 });
      await expect(page.locator("#strip a[aria-label^='Attempt 1, stopped']")).toBeVisible();
      await expect(page.locator("#strip [aria-label*=running]")).toHaveCount(0);
      await expect(page.locator("#result h2")).toHaveText("Attempt 1 was stopped");
      await expect(page.locator("#live")).toHaveCount(0);
      expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
    };
    await stopped();
    await page.reload();
    await stopped();
  } finally { proc.kill(); }
});

test("a second run from the form keeps status and Stop for the first, also after a reload (#116)", async ({ page }) => {
  const { proc, origin } = await start("slow");
  try {
    await page.goto(newRun(origin));
    const idOf = () => page.evaluate(() => JSON.parse(sessionStorage.getItem("robocoder.live")).map((r) => r.id));
    const begin = async (attempts, model) => {
      await fill(page, attempts, model);
      await page.locator("#nr-start").click();
      await expect(page.locator("#live")).toBeVisible();
    };
    await begin(8);
    await expect(page.locator("#runcard .line")).toContainText("is on attempt 1 of 8");
    // the robot stays a picture during a live run: without a GPU, loading its 3D scene holds up the status (docs/MASCOT.md, "Scenes")
    const robot = page.locator("#no-clip .scene3d");
    await expect(robot.locator("img")).toBeVisible();
    await expect(robot).not.toHaveAttribute("data-view");
    await page.goto(newRun(origin));
    await begin(4, "claude-test-held"); // stopped in attempt 1: a graded one would show its video, not the robot (#149)
    await expect(page.locator("#live [role=status]")).toContainText("Queued, position 1.");
    const [a, b] = await idOf();
    const item = (id) => page.locator(`#runlist a[href^="#/run/${id}"]`);
    await expect(page.locator("#runlist a[aria-current=true] .sub")).toContainText("queued, position 1");
    // the first run keeps its live status in the list while the second one is on screen
    await expect(item(a).locator(".sub")).toContainText("attempt 2 of 8", { timeout: 60000 });
    await page.reload();
    await expect(page.locator("#live [role=status]")).toContainText("Queued, position 1.");
    await expect(item(a).locator(".sub")).toContainText("of 8");
    // open the first run from the keyboard and stop it: only that one stops, and the second one starts
    await item(a).focus();
    await page.keyboard.press("Enter");
    await expect(page.locator("#runcard .line")).toContainText("of 8");
    await expect(item(b).locator(".sub")).toContainText("queued, position 1");
    await page.locator("#btn-stop").click();
    await item(b).focus(); // the row is redrawn when the run starts, and focus must survive that
    await expect(page.locator("#runcard .line")).toContainText("was stopped", { timeout: 90000 });
    await expect(item(b).locator(".sub")).toContainText("attempt 1 of 4", { timeout: 60000 });
    await expect(item(b)).toBeFocused();
    await item(b).click();
    await expect(page.locator("#live [role=status]")).toContainText("is running.");
    await expect(item(a).locator(".sub")).toContainText("stopped");
    await page.locator("#btn-stop").click();
    await expect(page.locator("#runcard .line")).toContainText("was stopped", { timeout: 90000 });
    await expect(robot).toHaveAttribute("data-view"); // no run is live any more
  } finally { proc.kill(); }
});

test("a full queue started from one tab leaves connections free: the last run can still be stopped (#116)", async ({ page }) => {
  const { proc, origin } = await start("slow");
  try {
    await page.goto(newRun(origin));
    for (let i = 0; i < 6; i++) { // 1 running + 5 waiting; a browser allows 6 connections per host
      if (i) await page.evaluate(() => { location.hash = "#/new"; });
      await fill(page, 8);
      await page.locator("#nr-start").click();
      await expect(page.locator("#live [role=status]")).toContainText(i ? `Queued, position ${i}.` : "Attempt 1 is running.");
    }
    await expect(page.locator("#runlist .mark-wait")).toHaveCount(5);
    await page.locator("#btn-stop").click();
    await expect(page.locator("#runcard .line")).toContainText("was stopped");
    // a waiting run that is not on screen still moves up in the list
    await page.locator("#runlist .sub", { hasText: "queued, position 1" }).click();
    await page.locator("#btn-stop").click();
    await expect(page.locator("#runcard .line")).toContainText("was stopped");
    await expect(page.locator("#runlist .sub", { hasText: "queued, position 1" })).toHaveCount(1);
    await expect(page.locator("#runlist .sub", { hasText: "queued, position 4" })).toHaveCount(0);
  } finally { proc.kill(); }
});

test("a waiting run the server no longer knows reads connection lost and is not polled for ever", async ({ page }) => {
  const { proc, origin } = await start("slow");
  try {
    await page.goto(newRun(origin));
    for (const text of ["Attempt 1 is running.", "Queued, position 1."]) {
      await page.evaluate(() => { location.hash = "#/new"; });
      await fill(page, 8);
      await page.locator("#nr-start").click();
      await expect(page.locator("#live [role=status]")).toContainText(text);
    }
    const [a, b] = await page.evaluate(() => JSON.parse(sessionStorage.getItem("robocoder.live")).map((r) => r.id));
    let polls = 0;
    await page.route(`**/api/runs/${b}`, (r) => { polls += 1; return r.fulfill({ status: 404, body: "{}" }); }); // as after a server restart
    await page.locator(`#runlist a[href="#/run/${a}"]`).click();
    await expect(page.locator(`#runlist a[href="#/run/${b}"] .sub`)).toContainText("connection lost");
    await page.waitForTimeout(3500); // two poll intervals
    expect(polls).toBe(1);
    await page.locator("#btn-stop").click();
    await expect(page.locator("#runcard .line")).toContainText("was stopped", { timeout: 90000 });
  } finally { proc.kill(); }
});
