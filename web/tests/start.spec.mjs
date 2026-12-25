// Start page and "Try a demo" (#/start, docs/WEB_FIRST.md W6b), against the real `robocoder serve`.
import { test, expect } from "@playwright/test";
import { spawn } from "node:child_process";
import { resolve } from "node:path";

const python = process.env.ROBOCODER_PYTHON || "python3";
const repo = resolve(import.meta.dirname, "..", "..");
const SLOW = [resolve(import.meta.dirname, "support", "scripted_serve.py"), "slow"]; // the same server with a slow fake LLM
const page_ = (data, hash) => `/web/index.html?data=${encodeURIComponent(`/web/fixtures/${data}.json`)}${hash}`;
const START = page_("empty", "#/start");
test.use({ viewport: { width: 1440, height: 900 }, reducedMotion: "reduce", actionTimeout: 10000 });

async function serve(args = ["-m", "robocoder.cli", "serve", "--port", "0"]) {
  const proc = spawn(python, args, { cwd: repo, env: { ...process.env, PYTHONPATH: repo }, stdio: ["ignore", "pipe", "pipe"] });
  const origin = await new Promise((ok, fail) => {
    let out = "";
    const timer = setTimeout(() => { proc.kill(); fail(new Error("serve did not start: " + out)); }, 30000);
    proc.on("exit", (c) => { clearTimeout(timer); fail(new Error(`serve exited ${c}: ${out}`)); });
    for (const s of [proc.stdout, proc.stderr]) s.on("data", (d) => { out += d; const m = out.match(/http:\/\/127\.0\.0\.1:\d+/); if (m) { clearTimeout(timer); ok(m[0]); } });
  });
  return { proc, origin };
}
function watch(page, allow) {
  const errs = [];
  page.on("console", (m) => { if (m.type() === "error" && !allow?.test(m.location()?.url || "")) errs.push(m.text()); });
  page.on("pageerror", (e) => errs.push(String(e)));
  return errs;
}
const demo = (page) => page.getByRole("button", { name: "Try a demo" });
const noSideScroll = async (page) => expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
// Fill the server with slow runs of a fake LLM, outside the page under test.
const fill = (page, n) => page.evaluate(async (count) => {
  const { csrf } = await (await fetch("/api/session")).json();
  for (let i = 0; i < count; i++) {
    const r = await fetch("/api/runs", { method: "POST", headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf, "X-Api-Key": "sk-ant-test-0123456789abcdefghij" }, body: JSON.stringify({ task_id: "cartpole_balance", provider: "anthropic", model: "claude-test-1", max_attempts: 8 }) });
    if (r.status !== 202) throw new Error(String(r.status));
  }
}, n);

test.describe("robocoder serve", () => {
  let srv;
  test.beforeAll(async () => { srv = await serve(); });
  test.afterAll(() => srv?.proc.kill());

  for (const viewport of [{ width: 1440, height: 900 }, { width: 390, height: 844 }]) {
    test(`from the empty runs page to a finished demo that says what is next, keyboard only (${viewport.width}px)`, async ({ page }) => {
      test.setTimeout(90000);
      await page.setViewportSize(viewport);
      const errs = watch(page);
      const posts = [];
      page.on("request", (r) => { if (r.method() === "POST") posts.push(r); });
      await page.goto(srv.origin + page_("empty", "#/"));
      await expect(page.locator("#no-runs")).toContainText("No runs yet.");
      await expect(page.locator("#no-runs a")).toHaveText("New run");
      await noSideScroll(page);
      await demo(page).focus();
      await page.keyboard.press("Enter");

      await expect(page).toHaveURL(/#\/start$/);
      const section = page.locator('[data-route="start"]');
      await expect(section.locator("h1")).toBeFocused();
      await expect(section).toContainText("needs no API key");
      await expect(section).toContainText("does not solve the task");
      await expect(section, "no read-only note while the server runs").not.toContainText("robocoder serve");
      await expect(section.locator(".btn.primary")).toHaveText(["Try a demo"]);
      await noSideScroll(page);
      expect(posts, "opening the page starts nothing").toEqual([]);
      const task = page.getByLabel("Task");
      await expect(task).toHaveValue("cartpole_balance");
      await page.keyboard.press("Tab");
      await expect(task).toBeFocused();
      await page.keyboard.press("Tab");
      await expect(demo(page)).toBeFocused();
      await page.keyboard.press("Enter");

      await expect(page).toHaveURL(/#\/run\/live$/);
      await expect(page.locator("#runcard h1")).toHaveText("cartpole_balance");
      await expect(page.locator("#runcard .line")).toContainText("ran out of attempts", { timeout: 60000 });
      const next = page.locator("#demo-next");
      await expect(next).toContainText("baseline");
      await expect(next).toContainText("not added to the leaderboard");
      await noSideScroll(page);

      expect(posts).toHaveLength(1);
      expect(posts[0].postDataJSON()).toEqual({ agent: "scripted", task_id: "cartpole_balance" });
      const headers = await posts[0].allHeaders();
      expect(headers["x-csrf-token"]).toBeTruthy();
      expect(headers).not.toHaveProperty("x-api-key");
      const kept = await page.evaluate(() => ({ local: { ...localStorage }, session: { ...sessionStorage } }));
      expect(kept.local).toEqual({});
      expect(Object.keys(kept.session)).toEqual(["robocoder.live"]);

      await page.reload(); // the finished demo is found again and still says what is next
      await expect(next).toContainText("baseline");
      await next.getByRole("link", { name: "start a run with your own model" }).click();
      await expect(page).toHaveURL(/#\/new\?task=cartpole_balance$/);
      await expect(page.locator("#nr-task")).toHaveValue("cartpole_balance");
      expect(errs).toEqual([]);
    });
  }

  test("the chosen task is the one that runs", async ({ page }) => {
    await page.route("**/api/runs", (r) => (r.request().method() === "POST" ? r.fulfill({ status: 400, json: { error: "unknown task" } }) : r.continue()));
    await page.goto(srv.origin + START);
    await page.getByLabel("Task").selectOption("arm_reach");
    const post = page.waitForRequest((r) => r.method() === "POST");
    await demo(page).click();
    expect((await post).postDataJSON()).toEqual({ agent: "scripted", task_id: "arm_reach" });
    await expect(page.getByRole("alert")).toContainText("unknown task");
  });

  test("a server that stopped answering is named, and the button works again", async ({ page }) => {
    await page.goto(srv.origin + START);
    await expect(demo(page)).toBeVisible();
    await page.route("**/api/runs", (r) => r.abort());
    await demo(page).click();
    await expect(page.getByRole("alert")).toContainText("did not answer");
    await page.route("**/api/session", (r) => r.abort());
    await demo(page).click();
    await expect(page.getByRole("alert")).toContainText("did not answer");
    await page.unrouteAll();
    await demo(page).click();
    await expect(page).toHaveURL(/#\/run\/live$/);
  });

  test("a second press while the demo starts sends nothing, and leaving the page is respected", async ({ page }) => {
    let release;
    const held = new Promise((r) => { release = r; });
    let posts = 0;
    await page.route("**/api/runs", async (r) => { posts += 1; await held; await r.continue(); });
    await page.goto(srv.origin + START);
    await demo(page).focus();
    await page.keyboard.press("Enter");
    await expect.poll(() => posts).toBe(1);
    await page.keyboard.press("Enter");
    await page.locator("#nav-tasks").click();
    await expect(page.locator('[data-route="tasks"]')).toBeVisible();
    const reply = page.waitForResponse((r) => r.request().method() === "POST");
    release();
    expect((await reply).status()).toBe(202);
    await page.waitForTimeout(200);
    await expect(page).toHaveURL(/#\/tasks$/);
    expect(posts).toBe(1);
  });
});

test("a waiting demo survives a reload and can be stopped; a stopped demo still says what is next", async ({ page }) => {
  test.setTimeout(90000);
  const { proc, origin } = await serve(SLOW);
  try {
    await page.goto(origin + START);
    await fill(page, 1);
    await demo(page).click();
    await expect(page.locator("#live")).toContainText("Queued, position 1.");
    await expect(page.locator("#demo-next")).toHaveCount(0);
    await page.reload();
    await expect(page.locator("#live")).toContainText("Queued, position 1.");
    await page.locator("#btn-stop").click();
    await expect(page.locator("#runcard .line")).toContainText("was stopped", { timeout: 60000 });
    await expect(page.locator("#demo-next")).toContainText("start a run with your own model");
  } finally { proc.kill(); }
});

test("a full queue is named, and the button keeps focus", async ({ page }) => {
  const { proc, origin } = await serve(SLOW);
  try {
    await page.goto(origin + START);
    await fill(page, 6); // 1 running, 5 waiting
    await demo(page).focus();
    await page.keyboard.press("Enter");
    await expect(page.getByRole("alert")).toContainText("queue is full");
    await expect(page).toHaveURL(/#\/start$/);
    await expect(demo(page)).toBeFocused();
    await expect(demo(page)).toBeEnabled();
  } finally { proc.kill(); }
});

test("a server open to other machines refuses the demo, and the page says so", async ({ page }) => {
  const { proc, origin } = await serve(["-m", "robocoder.cli", "serve", "--port", "0", "--allow-non-loopback"]);
  try {
    await page.goto(origin + START);
    await demo(page).click();
    await expect(page.getByRole("alert")).toContainText("--allow-non-loopback");
    await expect(page).toHaveURL(/#\/start$/);
  } finally { proc.kill(); }
});

test("static server: read-only text, no demo button, one way on", async ({ page }) => {
  const errs = watch(page, /\/api\/session$/);
  const calls = [];
  page.on("request", (r) => { if (r.url().includes("/api/runs")) calls.push(r.url()); });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(page_("empty", "#/"));
  await demo(page).click();
  const section = page.locator('[data-route="start"]');
  await expect(section).toContainText("The demo needs robocoder serve");
  await expect(section).toContainText("read-only");
  await expect(section.getByRole("button")).toHaveCount(0);
  await expect(section.locator(".btn.primary")).toHaveText(["View saved runs"]);
  await expect(section.locator("h1")).toBeFocused();
  await noSideScroll(page);
  expect(calls).toEqual([]);
  expect(errs).toEqual([]);
});
