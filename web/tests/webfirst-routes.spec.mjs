import { test, expect } from "@playwright/test";
import { spawn } from "node:child_process";
import { resolve } from "node:path";

const DATA = encodeURIComponent("/web/fixtures/workbench.json");
const staticUrl = (hash) => `/web/index.html?data=${DATA}${hash}`;

// Every route listed in docs/WEB_FIRST.md section 3.
const SECTION3_ROUTES = [
  { hash: "#/start", titleRe: /First run/i, h1Re: /First run/i, nav: null },
  { hash: "#/", titleRe: /Runs/i, h1Re: /\S+/, nav: "Runs" },
  { hash: "#/run/wb-claude-arm", titleRe: /wb-claude-arm|arm_reach/i, h1Re: /arm_reach/i, nav: "Runs" },
  { hash: "#/new", titleRe: /New run/i, h1Re: /Start a run|New run/i, nav: null },
  { hash: "#/jobs", titleRe: /Jobs/i, h1Re: /Jobs/i, nav: "Jobs" },
  { hash: "#/job/demo-job-1", titleRe: /Job/i, h1Re: /Job/i, nav: "Jobs" },
  { hash: "#/tasks", titleRe: /Tasks/i, h1Re: /Tasks/i, nav: "Tasks" },
  { hash: "#/tasks/new", titleRe: /New task/i, h1Re: /New task|Create a task/i, nav: "Tasks" },
  { hash: "#/eval", titleRe: /Try a controller/i, h1Re: /Try a controller/i, nav: null },
  { hash: "#/suites", titleRe: /Suites/i, h1Re: /Suites/i, nav: null },
  { hash: "#/leaderboard", titleRe: /Leaderboard/i, h1Re: /Leaderboard/i, nav: "Leaderboard" },
  { hash: "#/integrity", titleRe: /Integrity/i, h1Re: /Integrity/i, nav: null },
  { hash: "#/settings", titleRe: /Setup and health/i, h1Re: /Setup and health/i, nav: null },
];

function watch(page, { allowStaticSessionProbe = false } = {}) {
  const errs = [];
  page.on("console", (m) => {
    if (m.type() !== "error") return;
    // Static web/server.mjs intentionally has no /api/session endpoint; #/new and the placeholder pages probe it to show their read-only note.
    if (allowStaticSessionProbe && /\/api\/session$/.test(m.location()?.url || "") && /404/.test(m.text())) return;
    errs.push(`console: ${m.text()} (${m.location()?.url || ""})`);
  });
  page.on("pageerror", (e) => errs.push(`pageerror: ${e}`));
  page.on("requestfailed", (r) => {
    if (!(r.url().endsWith(".mp4") && /ABORTED/.test(r.failure()?.errorText ?? ""))) errs.push(`failed: ${r.url()}`);
  });
  return errs;
}

async function assertRoute(page, baseHref, route) {
  await page.goto(`${baseHref}${route.hash}`);
  const h1 = page.locator("#app h1");
  await expect(h1, `${route.hash} renders exactly one h1`).toHaveCount(1);
  await expect(h1, `${route.hash} h1 text`).toHaveText(route.h1Re);
  await expect(h1, `${route.hash} focuses h1 on navigation`).toBeFocused();
  await expect(page, `${route.hash} updates document title`).toHaveTitle(route.titleRe);
  if (route.nav) {
    await expect(page.locator('nav[aria-label="Main"] a[aria-current="page"]'), `${route.hash} active nav`).toHaveText(route.nav);
  } else {
    await expect(page.locator('nav[aria-label="Main"] a[aria-current="page"]'), `${route.hash} no active nav`).toHaveCount(0);
  }
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
  expect(overflow, `${route.hash} no horizontal overflow`).toBeLessThanOrEqual(0);
}

test.describe("W0a routes under web/server.mjs", () => {
  for (const vp of [{ width: 1440, height: 900 }, { width: 390, height: 844 }]) {
    test(`every section 3 route renders one h1, focuses it, updates title, zero console errors (${vp.width}px)`, async ({ page }) => {
      await page.setViewportSize(vp);
      const errs = watch(page, { allowStaticSessionProbe: true });
      const seenTitles = new Set();
      for (const r of SECTION3_ROUTES) {
        await assertRoute(page, `/web/index.html?data=${DATA}`, r);
        seenTitles.add(await page.title());
      }
      expect(seenTitles.size).toBe(SECTION3_ROUTES.length);
      expect(errs).toEqual([]);
    });
  }

  test("route table in web/pages/routes.js drives parseHash and nav metadata", async ({ page }) => {
    const errs = watch(page);
    await page.goto(staticUrl("#/"));
    await expect(page.locator("#app h1")).toHaveCount(1);
    const info = await page.evaluate(async () => {
      const mod = await import("/web/pages/routes.js");
      return {
        hasRoutes: Array.isArray(mod.ROUTES) && mod.ROUTES.length >= 14,
        hasNav: Array.isArray(mod.NAV_ENTRIES) && mod.NAV_ENTRIES.length >= 3,
        hasParse: typeof mod.parseHash === "function",
        allHaveShape: mod.ROUTES.every((r) => typeof r.name === "string" && r.pattern instanceof RegExp && "nav" in r && "load" in r),
        parsedJob: mod.parseHash("#/job/abc%20123").id,
        parsedJobSlash: mod.parseHash("#/job/demo-job-1/").id,
        parsedRunSlash: mod.parseHash("#/run/wb-claude-arm/").id,
        parsedDetailsSlash: mod.parseHash("#/details/run/wb-claude-arm/").id,
        parsedTasksNew: mod.parseHash("#/tasks/new").name,
        parsedUnknown: mod.parseHash("#/does-not-exist").name,
      };
    });
    expect(info).toEqual({
      hasRoutes: true,
      hasNav: true,
      hasParse: true,
      allHaveShape: true,
      parsedJob: "abc 123",
      parsedJobSlash: "demo-job-1",
      parsedRunSlash: "wb-claude-arm",
      parsedDetailsSlash: "wb-claude-arm",
      parsedTasksNew: "tasks-new",
      parsedUnknown: "runs",
    });
    expect(errs).toEqual([]);
  });

  test("edge routes: #/run/live, #/tasks?from=nav, unknown hash, 48-hex job ID reflow at 390px and 320px", async ({ page }) => {
    const errs = watch(page, { allowStaticSessionProbe: true });
    await page.setViewportSize({ width: 390, height: 844 });
    // #/run/live renders one h1, focuses it, sets Live run title.
    await page.goto(staticUrl("#/run/live"));
    await expect(page.locator("#app h1")).toHaveCount(1);
    await expect(page.locator("#app h1")).toBeFocused();
    await expect(page).toHaveTitle(/Live run/i);
    // A query string does not stop #/tasks from matching.
    await page.goto(staticUrl("#/tasks?from=nav"));
    await expect(page.locator('[data-route="tasks"]')).toBeVisible();
    await expect(page.locator("#app h1")).toBeFocused();
    // Unknown route degrades to runs view with zero console errors.
    await page.goto(staticUrl("#/unknown-route-xyz"));
    await expect(page.locator("#app h1")).toHaveCount(1);
    await expect(page.locator("#app h1")).toBeFocused();
    // 48-hex job ID (mint_run_id shape) does not overflow horizontally at 390px or 320px.
    const hexId = "0123456789abcdef0123456789abcdef0123456789abcdef";
    for (const width of [390, 320]) {
      await page.setViewportSize({ width, height: 844 });
      await page.goto(staticUrl(`#/job/${hexId}`));
      await expect(page.locator("#app h1")).toHaveCount(1);
      await expect(page.locator("#app h1")).toBeFocused();
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
      expect(overflow, `48-hex job id overflow at ${width}px`).toBeLessThanOrEqual(0);
    }
    expect(errs).toEqual([]);
  });

  test("same-path query change does not steal focus back to h1", async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    const errs = watch(page);
    await page.goto(staticUrl("#/run/wb-claude-arm?a=1"));
    await expect(page.locator("#runcard h1")).toBeFocused();
    // Switch attempt via query change on the same run path.
    const att2 = page.locator("#strip a").nth(1);
    await att2.click();
    await expect(page).toHaveURL(/#\/run\/wb-claude-arm\?a=2/);
    await expect(page.locator("#runcard h1")).not.toBeFocused();
    expect(errs).toEqual([]);
  });

  test("stale async #/new render does not overwrite #/tasks", async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    const errs = watch(page);
    let releaseSession;
    const sessionGate = new Promise((r) => { releaseSession = r; });
    await page.route("**/api/session", async (route) => {
      await sessionGate;
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ csrf: "tok", tasks: ["cartpole_balance"], providers: ["anthropic"] }),
      });
    });
    await page.goto(staticUrl("#/new"));
    // Leave #/new for #/tasks before /api/session resolves.
    await page.locator("#nav-tasks").click();
    await expect(page.locator('[data-route="tasks"]')).toBeVisible();
    releaseSession();
    // Allow microtasks/network callbacks to flush, then verify #/tasks was not overwritten by #newrun.
    await page.waitForTimeout(100);
    await expect(page.locator('[data-route="tasks"]')).toBeVisible();
    await expect(page.locator("#newrun")).toHaveCount(0);
    expect(errs).toEqual([]);
  });

  test("#/play is gone: old links open the runs workbench, no page links to it, play.js is not served", async ({ page, request }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    const errs = watch(page, { allowStaticSessionProbe: true });
    for (const old of ["#/play", "#/play/wb-claude-arm/1", "#/play/a/b/c"]) {
      await page.goto(staticUrl(old));
      await expect(page.locator("#runcard h1"), old).toBeFocused();
      await expect(page, old).toHaveTitle(/^Runs/);
      await expect(page.locator("#play"), old).toHaveCount(0);
    }
    for (const r of SECTION3_ROUTES) {
      await assertRoute(page, `/web/index.html?data=${DATA}`, r);
      await expect(page.locator('a[href^="#/play"]'), `${r.hash} links to #/play`).toHaveCount(0);
      await expect(page.locator("body"), r.hash).not.toContainText(/playground/i);
    }
    // The Tasks nav entry still works from the keyboard.
    await page.locator("#nav-tasks").focus();
    await page.keyboard.press("Enter");
    await expect(page).toHaveURL(/#\/tasks$/);
    await expect(page.locator("#app h1")).toBeFocused();
    expect(errs).toEqual([]);
    expect((await request.get("/web/play.js")).status()).toBe(404);
  });

  test("keyboard-only path navigates across routes and moves focus to each h1", async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    const errs = watch(page, { allowStaticSessionProbe: true });
    await page.goto(staticUrl("#/start"));
    await expect(page.locator("#app h1")).toBeFocused();
    // Tab to the page's primary action link and activate with Enter.
    await page.keyboard.press("Tab");
    const tag = await page.evaluate(() => document.activeElement?.tagName);
    expect(["A", "BUTTON"]).toContain(tag);
    await page.keyboard.press("Enter");
    await expect(page).not.toHaveURL(/#\/start$/);
    await expect(page.locator("#app h1")).toHaveCount(1);
    await expect(page.locator("#app h1")).toBeFocused();
    // Navigate via header nav using keyboard only.
    await page.locator("#nav-leaderboard").focus();
    await page.keyboard.press("Enter");
    await expect(page).toHaveURL(/#\/leaderboard$/);
    await expect(page.locator("#lb h1")).toBeFocused();
    await expect(page).toHaveTitle(/Leaderboard/i);
    expect(errs).toEqual([]);
  });

  test("prefers-reduced-motion: reduce keeps routes usable with zero console errors", async ({ page }) => {
    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.setViewportSize({ width: 1440, height: 900 });
    const errs = watch(page, { allowStaticSessionProbe: true });
    for (const hash of ["#/start", "#/jobs", "#/leaderboard", "#/settings", "#/tasks"]) {
      await page.goto(staticUrl(hash));
      await expect(page.locator("#app h1")).toHaveCount(1);
      await expect(page.locator("#app h1")).toBeFocused();
    }
    const transitionDuration = await page.evaluate(() => getComputedStyle(document.getElementById("new-run")).transitionDuration);
    expect(transitionDuration).toBe("0s");
    expect(errs).toEqual([]);
  });
});

test.describe("W0a routes under robocoder serve", () => {
  const python = process.env.ROBOCODER_PYTHON || "python3";
  const repo = resolve(import.meta.dirname, "..", "..");
  let proc;
  let origin;

  test.beforeAll(async () => {
    proc = spawn(python, ["-m", "robocoder.cli", "serve", "--port", "0"], {
      cwd: repo,
      env: { ...process.env, PYTHONPATH: repo },
      stdio: ["ignore", "pipe", "pipe"],
    });
    origin = await new Promise((ok, fail) => {
      let out = "";
      const timer = setTimeout(() => { proc.kill(); fail(new Error("serve did not start: " + out)); }, 20000);
      proc.on("exit", (c) => { clearTimeout(timer); fail(new Error("serve exited " + c + ": " + out)); });
      for (const s of [proc.stdout, proc.stderr]) s.on("data", (d) => {
        out += d;
        const m = out.match(/http:\/\/127\.0\.0\.1:(\d+)\//);
        if (m) { clearTimeout(timer); ok(`http://127.0.0.1:${m[1]}`); }
      });
    });
  });

  test.afterAll(() => proc?.kill());

  for (const vp of [{ width: 1440, height: 900 }, { width: 390, height: 844 }]) {
    test(`every section 3 route under robocoder serve (${vp.width}px, reduced motion)`, async ({ page }) => {
      await page.emulateMedia({ reducedMotion: "reduce" });
      await page.setViewportSize(vp);
      const errs = watch(page);
      for (const r of SECTION3_ROUTES) {
        await assertRoute(page, `${origin}/web/index.html?data=${DATA}`, r);
      }
      expect(errs).toEqual([]);
    });
  }
});
