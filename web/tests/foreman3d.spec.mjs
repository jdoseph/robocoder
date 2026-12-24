import { test, expect } from "@playwright/test";
import { spawn } from "node:child_process";
import { resolve } from "node:path";

// Software WebGL, so the canvas renders on machines without a GPU (CI).
test.use({ launchOptions: { args: ["--use-angle=swiftshader", "--enable-unsafe-swiftshader"] }, viewport: { width: 1440, height: 900 } });
test.describe.configure({ timeout: 90_000 });

const repo = resolve(import.meta.dirname, "..", "..");
const DOCS = "/docs/index.html";
const home = (hash = "#/", data = "/web/fixtures/workbench.json") => `/web/index.html?data=${encodeURIComponent(data)}${hash}`;
const VIEWS = [{ name: "docs hero", url: DOCS, sel: "#hero-foreman" }, { name: "workbench home", url: home(), sel: "#home-foreman" }];

function watch(page) {
  const seen = { errors: [], three: [], offsite: [] };
  page.on("console", (m) => { if (m.type() === "error" || m.type() === "warning") seen.errors.push(m.text()); });
  page.on("pageerror", (e) => seen.errors.push(String(e)));
  page.on("request", (r) => {
    if (r.url().includes("/vendor/three/")) seen.three.push(r.url());
    if (/^https?:/.test(r.url()) && !/^http:\/\/(localhost|127\.0\.0\.1):/.test(r.url())) seen.offsite.push(r.url());
  });
  return seen;
}
const is3d = (page, sel) => expect(page.locator(sel)).toHaveAttribute("data-view", "3d", { timeout: 45_000 });
// Screenshot pixels, decoded in the page: how many differ from the top-left background pixel, and how many match `test`.
async function pixels(page, sel, test = "false") {
  const b64 = (await page.locator(sel).screenshot()).toString("base64");
  const count = async (src, match) => {
    const img = new Image();
    img.src = `data:image/png;base64,${src}`;
    await img.decode();
    const c = document.createElement("canvas");
    Object.assign(c, { width: img.width, height: img.height });
    const g = c.getContext("2d");
    g.drawImage(img, 0, 0);
    const d = g.getImageData(0, 0, c.width, c.height).data;
    const at = 4 * (10 * c.width + Math.floor(c.width / 2)); // top middle: inside the rounded corners, above the hat
    let drawn = 0, hits = 0;
    for (let i = 0; i < d.length; i += 4) {
      if (Math.abs(d[i] - d[at]) + Math.abs(d[i + 1] - d[at + 1]) + Math.abs(d[i + 2] - d[at + 2]) > 40) drawn++;
      if (match(d[i], d[i + 1], d[i + 2])) hits++;
    }
    return { drawn: drawn / (d.length / 4), hits };
  };
  // sent as source text: the serve CSP blocks new Function() in the page
  return page.evaluate(`(${count})(${JSON.stringify(b64)}, (r, g, b) => ${test})`);
}
async function expectPng(page, sel) {
  await expect(page.locator(sel)).toHaveAttribute("data-view", "png");
  await expect(page.locator(`${sel} img`)).toBeVisible();
  await expect.poll(() => page.locator(`${sel} img`).evaluate((i) => i.naturalWidth)).toBe(1024);
  await expect(page.locator(`${sel} canvas:visible`)).toHaveCount(0);
}

for (const v of VIEWS) {
  test(`${v.name}: draws foreman on a canvas in place of the PNG, with no third-party request`, async ({ page }) => {
    const seen = watch(page);
    await page.goto(v.url);
    await is3d(page, v.sel);
    await expect(page.locator(`${v.sel} canvas`)).toBeVisible();
    await expect(page.locator(`${v.sel} img`)).toBeHidden();
    await expect.poll(async () => (await pixels(page, v.sel)).drawn).toBeGreaterThan(0.1);
    // the hat is terracotta: this is foreman, not just any triangle
    expect((await pixels(page, v.sel, "r > 150 && g < 140 && b < 110 && r - b > 70")).hits).toBeGreaterThan(200);
    expect(seen.errors).toEqual([]);
    expect(seen.offsite).toEqual([]);
  });

  test(`${v.name}: a drag turns foreman, and the wheel still scrolls the page`, async ({ page }) => {
    await page.goto(v.url);
    await is3d(page, v.sel);
    const eyes = async () => (await pixels(page, v.sel, "r > 230 && g > 150 && g < 215 && b < 105")).hits;
    await expect.poll(eyes).toBeGreaterThan(10);
    const box = await page.locator(`${v.sel} canvas`).boundingBox();
    const [x, y] = [box.x + box.width / 2, box.y + box.height / 2];
    await page.mouse.move(x, y);
    await page.mouse.down();
    await page.mouse.move(x + box.width / 2, y, { steps: 8 }); // half the height turns the camera half way round
    await expect.poll(eyes).toBe(0); // his back: no eyes, no chest light
    await page.mouse.up();
    if (v.url === DOCS) {
      await page.mouse.wheel(0, 200);
      await expect.poll(() => page.evaluate(() => scrollY)).toBeGreaterThan(0);
    }
  });

  test(`${v.name}: prefers-reduced-motion keeps the PNG and downloads no three.js; turning it off starts 3D, on stops it`, async ({ page }) => {
    const seen = watch(page);
    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.goto(v.url);
    await expectPng(page, v.sel);
    await page.waitForLoadState("networkidle");
    expect(seen.three).toEqual([]);
    await page.emulateMedia({ reducedMotion: "no-preference" });
    await is3d(page, v.sel);
    await page.emulateMedia({ reducedMotion: "reduce" });
    await expectPng(page, v.sel);
    expect(seen.errors).toEqual([]);
  });

  test(`${v.name}: a model that does not load leaves the PNG`, async ({ page }) => {
    const errs = [];
    page.on("pageerror", (e) => errs.push(String(e)));
    await page.route("**/foreman.glb", (r) => r.fulfill({ status: 200, body: "not a model" }));
    const asked = page.waitForRequest("**/foreman.glb");
    await page.goto(v.url);
    await asked;
    await expect(page.locator(`${v.sel} canvas`)).toHaveCount(0);
    await expectPng(page, v.sel);
    expect(errs).toEqual([]);
  });

  test(`${v.name}: a lost WebGL context brings the PNG back`, async ({ page }) => {
    await page.goto(v.url);
    await is3d(page, v.sel);
    await page.locator(`${v.sel} canvas`).evaluate((c) => c.getContext("webgl2").getExtension("WEBGL_lose_context").loseContext());
    await expectPng(page, v.sel);
  });

  test(`${v.name}: Tab passes the canvas and never lands inside it`, async ({ page }) => {
    await page.goto(v.url);
    await is3d(page, v.sel);
    const stops = [];
    for (let i = 0; i < 12; i++) {
      await page.keyboard.press("Tab");
      stops.push(await page.evaluate((sel) => {
        const a = document.activeElement;
        return a.closest(sel) ? "INSIDE" : a === document.body ? "end" : a.id || a.getAttribute("href") || a.tagName;
      }, v.sel));
    }
    expect(stops).not.toContain("INSIDE");
    expect(new Set(stops).size).toBeGreaterThan(1);
    // the stop after the foreman is reachable: the runs list on home, the ledger link in the docs
    expect(stops.some((s) => (v.url === DOCS ? s.includes("runs.csv") : s.startsWith("#/run/")))).toBe(true);
  });
}

test("docs hero loads three.js only once it scrolls into view", async ({ page }) => {
  const seen = watch(page);
  await page.route(`**${DOCS}`, async (r) => {
    const res = await r.fetch();
    await r.fulfill({ response: res, body: (await res.text()).replace('<header class="hero">', '<div style="height:3000px"></div>$&') });
  });
  await page.goto(DOCS);
  await expect(page.locator("#hero-foreman")).toHaveAttribute("data-view", "png");
  await page.waitForLoadState("networkidle");
  expect(seen.three).toEqual([]);
  await page.locator("#hero-foreman").scrollIntoViewIfNeeded();
  await is3d(page, "#hero-foreman");
  expect(seen.three.length).toBe(6);
});

test("docs hero at 390px: canvas above the heading, 200px wide, inside the page", async ({ page }) => {
  const seen = watch(page);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(DOCS);
  await is3d(page, "#hero-foreman");
  await expect.poll(async () => (await pixels(page, "#hero-foreman")).drawn).toBeGreaterThan(0.1);
  const box = await page.locator("#hero-foreman canvas").boundingBox();
  expect(box.width).toBe(200);
  expect(box.x).toBeGreaterThanOrEqual(0);
  expect(box.x + box.width).toBeLessThanOrEqual(390);
  expect((await page.locator("h1").boundingBox()).y).toBeGreaterThanOrEqual(box.y + box.height);
  expect(await page.locator("#hero-foreman canvas").evaluate((c) => c.style.touchAction)).toBe("pan-y");
  expect(seen.errors).toEqual([]);
});

test("workbench home at 390px: the 3D foreman is in the runs drawer, one foreman at a time, no sideways scroll", async ({ page }) => {
  const seen = watch(page);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(home());
  await expect(page.locator("#run-foreman")).toBeVisible();
  await expect(page.locator("#home-foreman")).toBeHidden();
  await page.waitForLoadState("networkidle");
  expect(seen.three).toEqual([]); // a closed drawer costs nothing
  await page.locator("#drawer-toggle").click();
  await is3d(page, "#home-foreman");
  await expect.poll(async () => (await pixels(page, "#home-foreman")).drawn).toBeGreaterThan(0.1);
  await expect(page.locator("#run-foreman")).toBeHidden();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  expect(seen.errors).toEqual([]);
});

const GREEN = "g > 150 && g - r > 70 && g - b > 50", RED = "r > 180 && g < 110 && b < 115 && Math.abs(g - b) < 30";
test("workbench home: the chest light is green after a pass and red after a fail, and replaces the 2D foreman", async ({ page }) => {
  for (const [solved, chest, colour, other] of [[true, "pass", GREEN, RED], [false, "fail", RED, GREEN]]) {
    await page.route("**/one-run.json", async (r) => {
      const runs = await (await page.request.get("/web/fixtures/workbench.json")).json();
      await r.fulfill({ json: [runs.find((x) => x.solved === solved && !x.stopped_reason)] });
    });
    await page.goto("about:blank");
    await page.goto(home("#/", "/web/fixtures/one-run.json"));
    await is3d(page, "#home-foreman");
    await expect(page.locator("#home-foreman")).toHaveAttribute("data-chest", chest);
    await expect(page.locator("#home-foreman canvas")).toHaveAttribute("aria-label", chest === "pass" ? "foreman, run passed" : "foreman, run failed");
    await expect.poll(async () => (await pixels(page, "#home-foreman", colour)).hits).toBeGreaterThan(8);
    expect((await pixels(page, "#home-foreman", other)).hits).toBeLessThan(5); // antialiased hat edge: 0 to 2; a lit chest: 11 to 23
    await expect(page.locator("#run-foreman")).toBeHidden();
    await page.unroute("**/one-run.json");
  }
});

test("run pages keep the 2D foreman; coming back to home reuses the same canvas", async ({ page }) => {
  const seen = watch(page);
  await page.goto(home());
  await is3d(page, "#home-foreman");
  await page.locator("#home-foreman canvas").evaluate((c) => { c.dataset.first = "yes"; });
  await page.locator("#runlist li a").nth(1).click();
  await expect(page.locator("#home-foreman")).toHaveCount(0);
  await expect(page.locator("#run-foreman")).toBeVisible();
  await page.locator("#nav-runs").click();
  await expect(page.locator("#home-foreman canvas[data-first=yes]")).toBeVisible();
  expect(seen.three.length).toBe(6);
  expect(seen.errors).toEqual([]);
});

test("pose: each state moves the hat its own way, and one-shots end at rest", async ({ page }) => {
  await page.goto(home());
  const r = await page.evaluate(async () => {
    const { pose } = await import("/web/foreman3d.js");
    const range = (m, k, end) => { const v = Array.from({ length: 400 }, (_, i) => pose(m, (i / 400) * end)[k]); return Math.max(...v) - Math.min(...v); };
    return {
      moves: { idle: range("idle", "hatTilt", 6.4), thinking: range("thinking", "hatTilt", 2.4), pass: range("pass", "hatSpin", 3.6), fail: range("fail", "hatY", 4.8), retry: range("retry", "hatY", 3), sleepy: range("sleepy", "hatY", 8) },
      arm: range("fail", "arm", 4.8),
      rest: ["pass", "fail", "retry"].map((m) => { const o = pose(m, 100); return [o.hatY, o.hatSpin, o.hatPitch, o.hatTilt, o.arm].map(Math.abs); }),
      droop: pose("fail", 100).lean > 0,
    };
  });
  for (const [m, d] of Object.entries(r.moves)) expect(d, m).toBeGreaterThan(0.04);
  expect(r.arm).toBeGreaterThan(1);
  expect(r.rest.flat()).toEqual(Array(15).fill(0));
  expect(r.droop).toBe(true);
});

test("under robocoder serve (strict CSP) the home foreman renders with zero console errors", async ({ page }) => {
  const proc = spawn(process.env.ROBOCODER_PYTHON || "python3", ["-m", "robocoder.cli", "serve", "--port", "0"], { cwd: repo, env: { ...process.env, PYTHONPATH: repo }, stdio: ["ignore", "pipe", "pipe"] });
  try {
    const origin = await new Promise((ok, fail) => {
      let out = "";
      const timer = setTimeout(() => fail(new Error(`serve did not start: ${out}`)), 30_000);
      proc.on("exit", (c) => fail(new Error(`serve exited ${c}: ${out}`)));
      for (const s of [proc.stdout, proc.stderr]) s.on("data", (d) => { out += d; const m = out.match(/http:\/\/127\.0\.0\.1:\d+/); if (m) { clearTimeout(timer); ok(m[0]); } });
    });
    const seen = watch(page);
    await page.goto(origin + home());
    await is3d(page, "#home-foreman");
    await expect.poll(async () => (await pixels(page, "#home-foreman")).drawn).toBeGreaterThan(0.1);
    expect(seen.errors).toEqual([]);
    expect(seen.offsite).toEqual([]);
  } finally { proc.kill(); }
});
