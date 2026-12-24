// Animated Blender scenes (docs/MASCOT.md, "Scenes"): the robot of a task where an attempt has no clip, and foreman with his clipboard on Tasks.
import { test, expect } from "@playwright/test";

test.use({ launchOptions: { args: ["--use-angle=swiftshader", "--enable-unsafe-swiftshader"] }, viewport: { width: 1280, height: 860 } });
test.describe.configure({ timeout: 90_000 });

const url = (hash) => `/web/index.html?data=${encodeURIComponent("/web/fixtures/workbench.json")}${hash}`;
const ROBOT = "#no-clip .scene3d";
const TASKS = '[data-route="tasks"] .scene3d';
const VIEWS = [{ name: "run page", hash: "#/run/wb-agy-cartpole", sel: ROBOT }, { name: "tasks", hash: "#/tasks", sel: TASKS }];

function watch(page) {
  const seen = { errors: [], files: [], offsite: [] };
  // the static server has no /api/session
  page.on("console", (m) => { if (m.type() === "error" && !/\/api\/session$/.test(m.location()?.url || "")) seen.errors.push(m.text()); });
  page.on("pageerror", (e) => seen.errors.push(String(e)));
  page.on("request", (r) => {
    if (/\/vendor\/three\/|\.glb$/.test(r.url())) seen.files.push(r.url().split("/").pop());
    if (/^https?:/.test(r.url()) && !/^http:\/\/localhost:/.test(r.url())) seen.offsite.push(r.url());
  });
  return seen;
}
const is3d = (page, sel) => expect(page.locator(sel)).toHaveAttribute("data-view", "3d", { timeout: 45_000 });
async function expectPng(page, sel) {
  await expect(page.locator(sel)).toHaveAttribute("data-view", "png");
  await expect(page.locator(`${sel} img`)).toBeVisible();
  await expect.poll(() => page.locator(`${sel} img`).evaluate((i) => i.naturalWidth)).toBe(600);
  await expect(page.locator(`${sel} canvas:visible`)).toHaveCount(0);
}
// Counts WebGL 2 contexts and frames asked for, from before the page's own scripts.
const count = (page) => page.addInitScript(() => {
  window.contexts = new Set();
  window.frames3d = 0;
  const get = HTMLCanvasElement.prototype.getContext;
  HTMLCanvasElement.prototype.getContext = function (...a) { const c = get.apply(this, a); if (c && a[0] === "webgl2") window.contexts.add(c); return c; };
  const raf = window.requestAnimationFrame.bind(window);
  window.requestAnimationFrame = (f) => raf((t) => { window.frames3d += 1; f(t); });
});
const frames = (page) => page.evaluate(() => window.frames3d);
const shot = async (page, sel) => (await page.locator(`${sel} canvas`).screenshot()).toString("base64");

for (const v of VIEWS) {
  test(`${v.name}: the picture becomes a moving canvas in the same place, with one WebGL context`, async ({ page }) => {
    const seen = watch(page);
    await count(page);
    await page.goto(url(v.hash));
    await expect(page.locator(`${v.sel} img`)).toBeVisible();
    const h1 = await page.locator("#app h1").boundingBox();
    await is3d(page, v.sel);
    await expect(page.locator(`${v.sel} canvas`)).toBeVisible();
    await expect(page.locator(`${v.sel} img`)).toBeHidden();
    const first = await shot(page, v.sel);
    await expect.poll(async () => (await shot(page, v.sel)) !== first).toBe(true);
    expect(await page.locator("#app h1").boundingBox()).toEqual(h1); // nothing jumped
    expect(await page.evaluate(() => window.contexts.size)).toBe(1);
    expect(await page.locator(`${v.sel}, ${v.sel} [style]`).evaluateAll((all) => all.filter((n) => n.hasAttribute("style")).length)).toBe(0);
    expect(await page.locator(v.sel).getAttribute("aria-hidden")).toBe("true");
    expect(seen.errors).toEqual([]);
    expect(seen.offsite).toEqual([]);
  });

  test(`${v.name}: reduced motion keeps the picture and downloads nothing; switching it off and on follows`, async ({ page }) => {
    const seen = watch(page);
    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.goto(url(v.hash));
    await expectPng(page, v.sel);
    await page.waitForTimeout(1500); // longer than the wait before a download
    expect(seen.files).toEqual([]);
    await page.emulateMedia({ reducedMotion: "no-preference" });
    await is3d(page, v.sel);
    await page.emulateMedia({ reducedMotion: "reduce" });
    await expectPng(page, v.sel);
  });

  test(`${v.name}: a model that does not load, or a lost context, leaves the picture`, async ({ page }) => {
    const errs = [];
    page.on("pageerror", (e) => errs.push(String(e)));
    await page.route("**/cartpole.glb", (r) => r.fulfill({ status: 200, body: "not a model" }));
    const asked = page.waitForResponse("**/cartpole.glb");
    await page.goto(url(v.hash));
    await asked;
    await page.waitForTimeout(300);
    await expectPng(page, v.sel);
    await page.unroute("**/cartpole.glb");
    await page.reload();
    await is3d(page, v.sel);
    await page.locator(`${v.sel} canvas`).evaluate((c) => c.getContext("webgl2").getExtension("WEBGL_lose_context").loseContext());
    await expectPng(page, v.sel);
    expect(errs).toEqual([]);
  });

  test(`${v.name}, 390 px: fits the page`, async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto(url(v.hash));
    await page.locator(v.sel).scrollIntoViewIfNeeded();
    await is3d(page, v.sel);
    const box = await page.locator(`${v.sel} canvas`).boundingBox();
    expect(box.width).toBeGreaterThan(280);
    expect(box.x).toBeGreaterThanOrEqual(0);
    expect(box.x + box.width).toBeLessThanOrEqual(390);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  });
}

test("nothing loads before the robot scrolls into view, and it stops off screen and in a hidden tab", async ({ page }) => {
  const seen = watch(page);
  await count(page);
  await page.setViewportSize({ width: 390, height: 300 });
  await page.goto(url("#/run/wb-agy-cartpole"));
  await expect(page.locator(ROBOT)).toHaveAttribute("data-view", "png");
  await page.waitForTimeout(1500);
  expect(seen.files).toEqual([]);
  await page.locator(ROBOT).scrollIntoViewIfNeeded();
  await is3d(page, ROBOT);
  const still = async () => { await page.waitForTimeout(400); const n = await frames(page); await page.waitForTimeout(400); return (await frames(page)) - n; };
  expect(await still()).toBeGreaterThan(0);
  await page.evaluate(() => scrollTo(0, 0));
  expect(await still()).toBe(0);
  await page.locator(ROBOT).scrollIntoViewIfNeeded();
  expect(await still()).toBeGreaterThan(0);
  await page.evaluate(() => { Object.defineProperty(document, "hidden", { configurable: true, value: true }); document.dispatchEvent(new Event("visibilitychange")); });
  expect(await still()).toBe(0);
});

test("a click through Tasks downloads nothing", async ({ page }) => {
  const seen = watch(page);
  await page.goto(url("#/tasks"));
  await expect(page.locator(TASKS)).toBeVisible();
  await page.locator("#nav-leaderboard").click();
  await expect(page.locator("#lb")).toBeVisible();
  await page.waitForTimeout(1500);
  expect(seen.files).toEqual([]);
});

test("pages share one canvas and one context, and going back does not load again", async ({ page }) => {
  const seen = watch(page);
  await count(page);
  await page.goto(url("#/tasks"));
  await is3d(page, TASKS);
  await page.locator(`${TASKS} canvas`).evaluate((c) => { c.dataset.first = "yes"; });
  for (const [hash, sel] of [["#/run/wb-agy-cartpole", ROBOT], ["#/tasks", TASKS]]) {
    await page.evaluate((h) => { location.hash = h; }, hash);
    await is3d(page, sel);
    await expect(page.locator(`${sel} canvas[data-first=yes]`)).toBeVisible();
  }
  expect(await page.evaluate(() => window.contexts.size)).toBe(1);
  expect(seen.files.length).toBe(new Set(seen.files).size);
  expect(seen.errors).toEqual([]);
});

test("Tasks shows one foreman: the 2D one gives way to the one with the clipboard", async ({ page }) => {
  await page.goto(url("#/tasks"));
  const flat = page.locator('[data-route="tasks"] > .foreman');
  await expect(flat).toBeVisible();
  await is3d(page, TASKS);
  await expect(flat).toBeHidden();
  await page.emulateMedia({ reducedMotion: "reduce" });
  await expect(flat).toBeVisible();
});

test("home keeps the robot a picture beside the 3D foreman; a task without a model keeps its text", async ({ page }) => {
  await count(page);
  let task = "cartpole_balance";
  await page.route("**/one-run.json", async (r) => {
    const runs = await (await page.request.get("/web/fixtures/workbench.json")).json();
    await r.fulfill({ json: [{ ...runs.find((x) => x.run_id === "wb-agy-cartpole"), task }] });
  });
  const one = `/web/index.html?data=${encodeURIComponent("/web/fixtures/one-run.json")}`;
  await page.goto(`${one}#/`);
  await is3d(page, "#home-foreman");
  await page.waitForTimeout(1500);
  await expect(page.locator(`${ROBOT} img`)).toBeVisible();
  await expect(page.locator(`${ROBOT} canvas`)).toHaveCount(0);
  expect(await page.evaluate(() => window.contexts.size)).toBe(1);
  for (const [name, scene] of [["so101_reach", "reach"], ["so101_stack", "pick_place"], ["biped_balance", null], ["constructor", null]]) {
    task = name;
    await page.goto("about:blank");
    await page.goto(`${one}#/run/wb-agy-cartpole`);
    await expect(page.locator("#no-clip")).toContainText("No video for this attempt");
    if (!scene) { await expect(page.locator(ROBOT)).toHaveCount(0); continue; }
    await expect(page.locator(`${ROBOT} img`)).toHaveAttribute("src", `scenes/${scene}.png`);
    await is3d(page, ROBOT);
  }
});
