// Foreman across the web app (docs/MASCOT.md, "Where foreman is"): one per view, decorative, calm, and never in the way.
import { test, expect } from "@playwright/test";
import { readdirSync, statSync } from "node:fs";
import { join, resolve } from "node:path";
import { alphas, box, NO_BOX } from "./support/pictures.mjs";

const url = (hash, data = "workbench") => `/web/index.html?data=${encodeURIComponent(`/web/fixtures/${data}.json`)}${hash}`;
const SESSION = { csrf: "tok", tasks: ["cartpole_balance"], providers: ["anthropic"] };
const WIDTHS = [{ width: 1440, height: 900 }, { width: 390, height: 844 }];

// sel: the foreman of the view. png: a picture; otherwise the SVG face, with its expression and chest light. size: [desktop, phone] width.
const VIEWS = [
  { name: "leaderboard", hash: "#/leaderboard", sel: "#lb #lb-foreman", expr: "neutral", chest: "idle", size: [40, 32] },
  { name: "no runs", hash: "#/", data: "empty", sel: "#no-runs > .foreman", expr: "sleepy", chest: "idle", size: [120, 96] },
  { name: "no results", hash: "#/leaderboard", data: "empty", sel: "#no-results > .foreman", expr: "sleepy", chest: "idle", size: [120, 96] },
  { name: "nothing to rank (details)", hash: "#/details", data: "index", sel: "#ranking-empty > .foreman", expr: "sleepy", chest: "idle", size: [28, 28] },
  { name: "unknown run", hash: "#/run/does-not-exist", sel: ".card.solo > .foreman", expr: "confused", chest: "fail", size: [120, 96] },
  { name: "unknown run (details)", hash: "#/details/run/does-not-exist", sel: ".doc > .foreman", expr: "confused", chest: "fail", size: [120, 96] },
  { name: "unknown page", hash: "#/nope", sel: "#not-found > .foreman", expr: "confused", chest: "fail", size: [120, 96] },
  { name: "load error", hash: "#/", data: "missing", sel: "#load-error > .foreman", expr: "confused", chest: "fail", size: [120, 96], logs404: true },
  { name: "tasks", hash: "#/tasks", sel: '[data-route="tasks"] > .foreman', expr: "neutral", chest: "idle", size: [120, 96] },
  { name: "new task", hash: "#/tasks/new", sel: '[data-route="tasks-new"] > .foreman', expr: "neutral", chest: "idle", size: [120, 96] },
  { name: "first run", hash: "#/start", sel: '[data-route="start"] > .foreman', expr: "neutral", chest: "idle", size: [120, 96] },
  { name: "jobs", hash: "#/jobs", sel: '[data-route="jobs"] > .foreman', expr: "neutral", chest: "idle", size: [120, 96] },
  { name: "job", hash: "#/job/x1", sel: '[data-route="job"] > .foreman', expr: "neutral", chest: "idle", size: [120, 96] },
  { name: "try a controller", hash: "#/eval", sel: '[data-route="eval"] > .foreman', expr: "neutral", chest: "idle", size: [120, 96] },
  { name: "suites", hash: "#/suites", sel: '[data-route="suites"] > .foreman', expr: "neutral", chest: "idle", size: [120, 96] },
  { name: "integrity", hash: "#/integrity", sel: '[data-route="integrity"] > .foreman', expr: "neutral", chest: "idle", size: [120, 96] },
  { name: "settings", hash: "#/settings", sel: '[data-route="settings"] > .foreman', expr: "neutral", chest: "idle", size: [120, 96] },
  { name: "New run form", hash: "#/new", session: true, sel: "#newrun-form img", png: "pose-waving.png", size: [104, 80] },
  { name: "New run, read-only", hash: "#/new", sel: "#newrun-static img", png: "pose-waving.png", size: [104, 80] },
];

async function open(page, v) {
  await page.goto("about:blank"); // a hash-only change would keep the page and its session answer
  await page.unroute("**/api/session");
  if (v.session) await page.route("**/api/session", (r) => r.fulfill({ json: SESSION }));
  await page.goto(url(v.hash, v.data));
  await expect(page.locator(v.sel), v.name).toBeVisible();
}
function watch(page) {
  const errs = [];
  page.on("console", (m) => {
    // the static server has no /api/session, and the load-error view needs a missing data file
    if (m.type() === "error" && !/\/api\/session$|\/missing\.json$/.test(m.location()?.url || "")) errs.push(m.text());
  });
  page.on("pageerror", (e) => errs.push(String(e)));
  return errs;
}
// Foremans a person can see in the page (the brand mark in the header is the logo, not one of them).
const visibleForemans = (page) => page.evaluate(() => [...document.querySelectorAll('#app svg.foreman, #app img[src*="mascot/"], #app canvas')]
  .filter((n) => n.checkVisibility({ visibilityProperty: true })).map((n) => n.id || n.parentElement.id || n.tagName));

// A new picture must be saved at 2x the size it is shown at. The big picture from the kit, for the README, is the only exception.
const KIT = /^pose-front\.png$/;
test("mascot pictures stay small", () => {
  const dir = resolve(import.meta.dirname, "..", "mascot");
  const pictures = readdirSync(dir).filter((f) => !f.endsWith(".glb"));
  expect(pictures).toContain("pose-waving.png");
  const tooBig = pictures.map((f) => [f, statSync(join(dir, f)).size]).filter(([f, bytes]) => bytes > (KIT.test(f) ? 600_000 : 60_000));
  expect(tooBig).toEqual([]);
});

// He blinks: a still taken in a blink shows two thin lines (docs/MASCOT.md).
test("the still pictures of the 3D foreman have his eyes open", async ({ page }) => {
  await page.goto("/web/fixtures/mascot.html");
  for (const name of ["foreman-default", "chest-running", "chest-pass", "chest-fail"]) {
    const share = await page.evaluate(async (src) => { // height of the eyes as a share of the picture
      const img = new Image();
      img.src = src;
      await img.decode();
      const c = document.createElement("canvas");
      const [w, h] = [c.width, c.height] = [img.width, img.height];
      const g = c.getContext("2d");
      g.drawImage(img, 0, 0);
      const d = g.getImageData(0, 0, w, h).data;
      let rows = 0;
      for (let y = Math.round(h * 0.4); y < h * 0.6; y++) { // the face: below the hat, above the chest light
        let hits = 0;
        for (let i = 4 * y * w; i < 4 * (y + 1) * w; i += 4) if (d[i] > 225 && d[i + 1] > 150 && d[i + 1] < 215 && d[i + 2] < 135) hits++;
        if (hits > w / 200) rows++;
      }
      return rows / h;
    }, `/web/mascot/${name}.png`);
    expect(share, name).toBeGreaterThan(0.015);
  }
});

for (const vp of WIDTHS) {
  const phone = vp.width === 390;
  test.describe(`${vp.width}px`, () => {
    test.use({ viewport: vp });
    for (const v of VIEWS) {
      test(`${v.name}: one decorative foreman, clear of the content`, async ({ page }) => {
        const errs = watch(page);
        await open(page, v);
        expect(await visibleForemans(page)).toHaveLength(1);
        const fm = page.locator(v.sel);
        if (v.png) {
          await expect(fm).toHaveAttribute("alt", "");
          await expect(fm).toHaveAttribute("src", `mascot/${v.png}`);
          await expect.poll(() => fm.evaluate((i) => i.naturalWidth)).toBe(2 * v.size[0]); // sharp on a 2x screen, and no bigger
          expect(await box(fm)).toEqual(NO_BOX);
          expect(await alphas(fm)).toEqual([0, 0, 0, 0, 255]);
        } else {
          await expect(fm).toHaveAttribute("data-expr", v.expr);
          await expect(fm).toHaveAttribute("data-chest", v.chest);
          await expect(fm).toHaveAttribute("aria-hidden", "true");
          await expect(fm).not.toHaveAttribute("role");
        }
        await expect(fm).not.toHaveAttribute("tabindex");
        const m = await fm.evaluate((node) => {
          const b = node.getBoundingClientRect();
          const hit = (r) => r.width > 0 && r.height > 0 && r.left < b.right && r.right > b.left && r.top < b.bottom && r.bottom > b.top;
          const over = [];
          const walk = document.createTreeWalker(document.getElementById("shell"), NodeFilter.SHOW_TEXT);
          while (walk.nextNode()) {
            const range = document.createRange();
            range.selectNodeContents(walk.currentNode);
            if (walk.currentNode.data.trim() && [...range.getClientRects()].some(hit)) over.push(walk.currentNode.data);
          }
          for (const c of document.querySelectorAll("#shell a, #shell button, #shell input, #shell select")) if (hit(c.getBoundingClientRect())) over.push(c.outerHTML);
          return { width: b.width, left: b.left, right: b.right, over, page: document.documentElement.scrollWidth, styled: document.querySelectorAll("#app [style]").length };
        });
        expect(m.over).toEqual([]);
        expect(m.width).toBeCloseTo(v.size[phone ? 1 : 0], 0);
        expect(m.left).toBeGreaterThanOrEqual(0);
        expect(m.right).toBeLessThanOrEqual(vp.width);
        expect(m.page).toBeLessThanOrEqual(vp.width);
        expect(m.styled).toBe(0);
        expect(errs).toEqual([]);
      });
    }

    test("the main action of a view with a large foreman is on screen without scrolling", async ({ page }) => {
      for (const v of VIEWS.filter((x) => x.size[0] === 120 && !/details|load error/.test(x.name))) {
        await open(page, v);
        await expect(page.locator("#app a.btn").first(), v.name).toBeInViewport({ ratio: 1 });
      }
    });
  });
}

test("320px: no wired view scrolls sideways", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 700 });
  for (const v of VIEWS) {
    await open(page, v);
    expect(await page.evaluate(() => document.documentElement.scrollWidth), v.name).toBeLessThanOrEqual(320);
  }
});

test("reduced motion: nothing moves and the state still shows", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  for (const v of VIEWS) {
    await open(page, v);
    const moving = await page.locator(v.sel).evaluate((n) => document.getAnimations().filter((a) => n.contains(a.effect?.target)).length);
    expect(moving, v.name).toBe(0);
    if (v.chest === "fail") await expect(page.locator(`${v.sel} .chest-x`), v.name).toHaveCSS("opacity", "1");
  }
});

test("the keyboard never stops on foreman, and the heading still takes focus", async ({ page }) => {
  for (const v of VIEWS.filter((x) => !x.logs404)) {
    await open(page, v);
    if (!/details/.test(v.name)) await expect(page.locator("#app h1"), v.name).toBeFocused();
    const stops = await page.evaluate(() => [...document.querySelectorAll(".foreman, img")].filter((n) => n.tabIndex >= 0 || n.matches("[tabindex]")).length);
    expect(stops, v.name).toBe(0);
    await page.keyboard.press("Tab");
    expect(await page.evaluate(() => document.activeElement.tagName), v.name).toMatch(/^(A|BUTTON|INPUT|SELECT)$/);
  }
});

test("home and run pages have one foreman in one place: above the runs list, or in the run card while the list is a closed drawer", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" }); // PNG instead of WebGL
  await page.setViewportSize({ width: 1440, height: 900 });
  for (const hash of ["#/", "#/run/wb-claude-arm"]) {
    await page.setViewportSize({ width: 1200, height: 900 }); // the narrowest page with the list beside the card
    await page.goto("about:blank");
    await page.goto(url(hash));
    await expect(page.locator("#runlist > #home-foreman:first-child img")).toBeVisible();
    expect(await visibleForemans(page), hash).toEqual(["home-foreman"]);
    for (const width of [1199, 390]) {
      await page.setViewportSize({ width, height: 844 });
      expect(await visibleForemans(page), hash).toEqual(["run-foreman"]);
      await page.locator("#drawer-toggle").click();
      expect(await visibleForemans(page), hash).toEqual(["home-foreman"]);
      await page.locator("#drawer-toggle").click();
    }
  }
});

test("loading: a focused foreman beside Loading… until the data is in", async ({ page }) => {
  const errs = watch(page);
  let release;
  const held = new Promise((r) => { release = r; });
  await page.route("**/fixtures/workbench.json", async (r) => { await held; await r.continue(); });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(url("#/leaderboard"));
  const fm = page.locator("#app .foreman");
  await expect(fm).toBeVisible();
  await expect(fm).toHaveAttribute("data-expr", "focused");
  await expect(fm).toHaveAttribute("data-chest", "running");
  await expect(fm).toHaveAttribute("aria-hidden", "true");
  await expect(page.locator("#app")).toHaveText("Loading…");
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  release();
  await expect(page.locator("#lb h1")).toBeFocused();
  await expect(page.locator("#loading")).toHaveCount(0);
  expect(await visibleForemans(page)).toEqual(["lb-foreman"]);
  expect(errs).toEqual([]);
});

test("without JavaScript the page still says Loading…, and mascot.js failing to load does not break the details page", async ({ page, browser, baseURL }) => {
  const plain = await browser.newContext({ javaScriptEnabled: false, baseURL });
  const p = await plain.newPage();
  await p.goto(url("#/"));
  await expect(p.locator("#app")).toHaveText("Loading…");
  await plain.close();
  await page.route("**/mascot.js", (r) => r.abort());
  await page.goto(url("#/details", "index"));
  await expect(page.locator("#ranking-empty")).toHaveText(/^No ranking-eligible results yet/);
});

test("mascot.js that never answers does not hold up the details page or a load error", async ({ page }) => {
  await page.route("**/mascot.js", () => {}); // no answer at all
  await page.goto(url("#/details", "index"), { waitUntil: "commit" });
  await expect(page.locator("#ranking-empty")).toHaveText(/^No ranking-eligible results yet/);
  await page.goto("about:blank");
  await page.goto(url("#/", "missing"), { waitUntil: "commit" });
  await expect(page.locator("#load-error")).toHaveText(/^Could not load results/);
});

test("Page not found is not redrawn when a run started in this tab is found again, so focus stays", async ({ page }) => {
  const id = "a".repeat(48);
  await page.addInitScript((i) => sessionStorage.setItem("robocoder.live", JSON.stringify([{ id: i, token: "t" }])), id);
  let release;
  const held = new Promise((r) => { release = r; });
  let events = 0;
  await page.route("**/api/session", (r) => r.fulfill({ json: SESSION }));
  await page.route(`**/api/runs/${id}`, async (r) => { await held; await r.fulfill({ json: { status: "running", task: "cartpole_balance", provider: "anthropic", model: "m", max_attempts: 1 } }); });
  await page.route(`**/api/runs/${id}/**`, (r) => { events += 1; return r.abort(); });
  await page.goto(url("#/nope"));
  const back = page.locator("#not-found a.btn");
  await back.focus();
  release();
  await expect.poll(() => events).toBeGreaterThan(0); // the run was found and is followed
  await page.waitForTimeout(200);
  await expect(back).toBeFocused();
});

test("unknown pages say so; old #/play links and the runs page do not", async ({ page }) => {
  for (const hash of ["#/nope", "#/run", "#/leaderboard/x", "#/playful"]) {
    await page.goto(url(hash));
    await expect(page.locator("#not-found h1"), hash).toHaveText("Page not found");
    await expect(page, hash).toHaveTitle(/^Page not found/);
    await expect(page.locator('nav[aria-label="Main"] a[aria-current]'), hash).toHaveCount(0);
  }
  await page.locator("#not-found a.btn").focus();
  await page.keyboard.press("Enter");
  await expect(page.locator("#runcard h1")).toBeFocused();
  for (const hash of ["", "#", "#/", "#/play", "#/play/a/1"]) {
    await page.goto("about:blank");
    await page.goto(url(hash));
    await expect(page.locator("#runcard"), hash).toBeVisible();
    await expect(page.locator("#not-found"), hash).toHaveCount(0);
  }
});

test("the leaderboard foreman shows the check only when every integrity check passes", async ({ page }) => {
  const runs = [0, 1, 2, 3, 4].map((i) => ({
    run_id: `r${i}`, agent: "bot", model: "default", task: "cartpole_balance", solved: true, attempts_used: 1, total_wall_seconds: 5,
    started_at: "2026-01-01T00:00:00Z", harness_version: "0.1.0", heldout_mode: "salted", stopped_reason: null, agent_errors: [], score: 1, attempts: [],
    provenance: { model: "m", model_source: "reported", cli_version: "1.0", max_attempts: 3, harness_dirty: false, harness_git_sha: "a".repeat(40) },
    chain: { head: "x", attempts: [{}] },
  }));
  let verify = false;
  await page.route("**/fixtures/gate-test.json", (r) => r.fulfill({ json: runs }));
  await page.route("**/fixtures/gate.json", (r) => r.fulfill({ json: { audit_ok: true, verify_ok: verify } }));
  const fm = page.locator("#lb-foreman");
  await page.goto(url("#/leaderboard", "gate-test"));
  await expect(page.locator("#gate h2")).toHaveText("Not ranked yet");
  await expect(fm).toHaveAttribute("data-chest", "idle");
  verify = true;
  await page.reload();
  await expect(page.locator("#agents th").first()).toHaveText("Rank");
  await expect(page.locator("#gate")).toHaveCount(0);
  await expect(fm).toHaveAttribute("data-chest", "pass");
  await expect(fm.locator(".chest-check")).toHaveCSS("opacity", "1");
});

test.describe("brand hat tip", () => {
  const hat = (page) => page.locator(".brand .mark").evaluate((n) => {
    const s = getComputedStyle(n, "::after");
    return { shown: s.opacity, transform: s.transform, animation: s.animationName };
  });
  const REST = { shown: "0", transform: "none", animation: "none" };

  test("the hat tips on hover and keyboard focus, and goes back", async ({ page }) => {
    await page.goto(url("#/leaderboard"));
    await expect(page.locator("#lb h1")).toBeFocused();
    expect(await hat(page)).toEqual(REST);
    await page.locator(".brand").hover();
    const tipped = async () => { const h = await hat(page); return h.shown === "1" && /^matrix\(0\.98/.test(h.transform); };
    await expect.poll(tipped).toBe(true);
    await page.mouse.move(600, 500);
    await expect.poll(() => hat(page)).toEqual({ ...REST, transform: "none" });
    await page.locator("#drawer-toggle, #nav-runs").first().focus();
    await page.locator("#nav-runs").focus();
    await page.keyboard.press("Shift+Tab");
    if (!await page.locator(".brand").evaluate((n) => n === document.activeElement)) await page.keyboard.press("Shift+Tab");
    await expect(page.locator(".brand")).toBeFocused();
    await expect.poll(tipped).toBe(true);
  });

  test("reduced motion: no tip", async ({ page }) => {
    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.goto(url("#/leaderboard"));
    await page.locator(".brand").hover();
    await page.waitForTimeout(100);
    expect(await hat(page)).toEqual(REST);
  });
});
