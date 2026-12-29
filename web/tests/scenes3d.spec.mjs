// Animated Blender scenes (docs/MASCOT.md, "Scenes"): the robot of a task where an attempt has no clip, and foreman with his clipboard on Tasks.
import { test, expect } from "@playwright/test";

test.use({ launchOptions: { args: ["--use-angle=swiftshader", "--enable-unsafe-swiftshader"] }, viewport: { width: 1199, height: 860 } }); // the run list and its 3D foreman are in a closed drawer, so a scene is alone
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
  const moves = async () => { const n = await frames(page); await expect.poll(() => frames(page), { timeout: 15_000 }).toBeGreaterThan(n); }; // however slow the machine
  const drawn = async () => { await page.waitForTimeout(400); const n = await frames(page); await page.waitForTimeout(400); return (await frames(page)) - n; };
  await moves();
  await page.evaluate(() => scrollTo(0, 0));
  await expect.poll(drawn, { timeout: 15_000 }).toBe(0);
  await page.locator(ROBOT).scrollIntoViewIfNeeded();
  await moves();
  await page.evaluate(() => { Object.defineProperty(document, "hidden", { configurable: true, value: true }); document.dispatchEvent(new Event("visibilitychange")); });
  await expect.poll(drawn, { timeout: 15_000 }).toBe(0);
});

test("a click through Tasks downloads nothing", async ({ page }) => {
  const seen = watch(page);
  // The test holds the 1 s wait before a download, so a slow machine cannot run it out before the click.
  await page.addInitScript(() => {
    const [set, clear] = [window.setTimeout.bind(window), window.clearTimeout.bind(window)];
    window.setTimeout = (f, ms, ...a) => { if (ms !== 1000) return set(f, ms, ...a); window.held = f; return 1e9; };
    window.clearTimeout = (id) => { if (id === 1e9) window.held = null; else clear(id); };
  });
  await page.goto(url("#/tasks"));
  await page.waitForFunction(() => window.held);
  await page.locator("#nav-leaderboard").click();
  await expect(page.locator("#lb")).toBeVisible();
  await page.waitForFunction(() => window.held === null);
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

test("shaders compile a few at a time, so loading never blocks the page for their sum", async ({ page }) => {
  await page.addInitScript(() => {
    let now = 0;
    window.linked = { total: 0, most: 0 }; // most: in one task
    const link = WebGL2RenderingContext.prototype.linkProgram;
    WebGL2RenderingContext.prototype.linkProgram = function (p) {
      if (!now) setTimeout(() => { now = 0; });
      now += 1;
      window.linked = { total: window.linked.total + 1, most: Math.max(window.linked.most, now) };
      return link.call(this, p);
    };
  });
  await page.goto(url("#/tasks"));
  await is3d(page, TASKS);
  const { total, most } = await page.evaluate(() => window.linked);
  expect(total).toBeGreaterThan(8);
  expect(most).toBeLessThanOrEqual(4);
});

test("a scene that hangs or fails does not take the other scenes with it", async ({ page }) => {
  let release;
  const held = new Promise((ok) => { release = ok; });
  await page.route("**/clipboard.glb", async (r) => { await held; await r.fulfill({ status: 200, body: "not a model" }); });
  const asked = page.waitForRequest("**/clipboard.glb");
  await page.goto(url("#/tasks"));
  await asked;
  await page.evaluate(() => { location.hash = "#/run/wb-agy-cartpole"; });
  await is3d(page, ROBOT);
  release();
  await page.evaluate(() => { location.hash = "#/tasks"; });
  await page.waitForTimeout(1000);
  await expectPng(page, TASKS);
  await page.evaluate(() => { location.hash = "#/run/wb-agy-cartpole"; });
  await is3d(page, ROBOT);
});

test("the drawing follows the canvas when only the window changes size", async ({ page }) => {
  await page.goto(url("#/tasks"));
  await is3d(page, TASKS);
  const size = () => page.locator(`${TASKS} canvas`).evaluate((c) => [c.width - c.clientWidth, c.height - c.clientHeight]);
  await expect.poll(size).toEqual([0, 0]);
  await page.setViewportSize({ width: 390, height: 844 });
  await expect.poll(() => page.locator(`${TASKS} canvas`).evaluate((c) => c.clientWidth)).toBe(342);
  await expect.poll(size).toEqual([0, 0]);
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
  await page.setViewportSize({ width: 1280, height: 860 });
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
  for (const [name, scene] of [["so101_reach", "reach"], ["so101_stack", "pick_place"], ["so101_stack_three", "pick_place"], ["so101_insert", "insert"], ["so101_drawer", "pick_place"], ["biped_balance", "biped"], ["constructor", null]]) {
    task = name;
    await page.goto("about:blank");
    await page.goto(`${one}#/run/wb-agy-cartpole`);
    await expect(page.locator("#no-clip")).toContainText("No video for this attempt");
    if (!scene) { await expect(page.locator(ROBOT)).toHaveCount(0); continue; }
    await expect(page.locator(`${ROBOT} img`)).toHaveAttribute("src", `scenes/${scene}.png`);
    await is3d(page, ROBOT);
  }
});

test("a wide run page plays the robot beside the 3D foreman, one WebGL context each", async ({ page }) => {
  const seen = watch(page);
  await page.setViewportSize({ width: 1280, height: 860 });
  await count(page);
  await page.goto(url("#/run/wb-agy-cartpole"));
  await is3d(page, "#home-foreman");
  await is3d(page, ROBOT);
  expect(await page.evaluate(() => window.contexts.size)).toBe(2);
  expect(seen.errors).toEqual([]);
});

async function openInsert(page) {
  await page.route("**/one-run.json", async (r) => {
    const runs = await (await page.request.get("/web/fixtures/workbench.json")).json();
    await r.fulfill({ json: [{ ...runs.find((x) => x.run_id === "wb-agy-cartpole"), task: "so101_insert" }] });
  });
  await page.goto(`/web/index.html?data=${encodeURIComponent("/web/fixtures/one-run.json")}#/run/wb-agy-cartpole`);
  await expect(page.locator(`${ROBOT} img`)).toHaveAttribute("src", "scenes/insert.png");
}

test("so101_insert: the desk arm moves with a peg and a socket in place of the cube", async ({ page }) => {
  const seen = watch(page);
  await openInsert(page);
  await is3d(page, ROBOT);
  const first = await shot(page, ROBOT);
  await expect.poll(async () => (await shot(page, ROBOT)) !== first).toBe(true);
  expect(seen.files.filter((f) => f.endsWith(".glb")).sort()).toEqual(["arm.glb", "insert.glb"]);
  const shown = await page.evaluate(async () => { // the parts in the scene that its mixer moves
    const { AnimationMixer } = await import("/web/vendor/three/three.module.min.js");
    const update = AnimationMixer.prototype.update;
    const root = await new Promise((ok) => { AnimationMixer.prototype.update = function (dt) { ok(this.getRoot()); return update.call(this, dt); }; });
    AnimationMixer.prototype.update = update;
    const names = [];
    root.traverseVisible((n) => names.push(n.name));
    return ["wrist_roll_mesh", "peg_mesh", "socket_mesh", "cube_mesh", "target_mesh"].filter((n) => names.includes(n));
  });
  expect(shown).toEqual(["wrist_roll_mesh", "peg_mesh", "socket_mesh"]);
  expect(seen.errors).toEqual([]);
});

test("so101_insert: the picture stays under reduced motion, without WebGL and without its model", async ({ page }) => {
  const seen = watch(page);
  await page.emulateMedia({ reducedMotion: "reduce" });
  await openInsert(page);
  await page.waitForTimeout(1500); // longer than the wait before a download
  await expectPng(page, ROBOT);
  expect(seen.files).toEqual([]);
  await page.emulateMedia({ reducedMotion: "no-preference" });
  await page.route("**/insert.glb", (r) => r.fulfill({ status: 200, body: "not a model" }));
  const asked = page.waitForResponse("**/insert.glb");
  await page.reload();
  await asked;
  await page.waitForTimeout(300);
  await expectPng(page, ROBOT);
  await page.addInitScript(() => { HTMLCanvasElement.prototype.getContext = () => null; });
  seen.files.length = 0;
  await page.reload();
  await page.waitForTimeout(1500);
  await expectPng(page, ROBOT);
  expect(seen.files).toEqual([]);
});
