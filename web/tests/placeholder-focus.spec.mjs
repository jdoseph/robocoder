// UI audit 2026-12-24, item 4 (placeholder copy under serve) and item 6 (heading ring for keyboard only).
import { test, expect } from "@playwright/test";
import { spawn } from "node:child_process";
import { resolve } from "node:path";

const python = process.env.ROBOCODER_PYTHON || "python3";
const repo = resolve(import.meta.dirname, "..", "..");
const PAGE = `/web/index.html?data=${encodeURIComponent("/web/fixtures/workbench.json")}`;
const SERVER_PAGES = ["#/jobs", "#/job/demo-job-1", "#/eval", "#/suites", "#/integrity", "#/settings"];
const NOTE = /require robocoder serve/;
// Pages that are built: something only the real page has, without and with robocoder serve.
const BUILT_PAGES = [
  ["#/start", "The demo needs robocoder serve", "It runs the baseline"],
  ["#/tasks", "it lists the built-in and custom tasks", "Built-in tasks"],
  ["#/tasks/new", "it turns a plain-English goal into a custom task", "Drafted by"],
];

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
    const timer = setTimeout(() => { proc.kill(); fail(new Error("serve did not start: " + out)); }, 30000);
    proc.on("exit", (c) => { clearTimeout(timer); fail(new Error("serve exited " + c + ": " + out)); });
    for (const s of [proc.stdout, proc.stderr]) s.on("data", (d) => {
      out += d;
      const m = out.match(/http:\/\/127\.0\.0\.1:(\d+)\//);
      if (m) { clearTimeout(timer); ok(`http://127.0.0.1:${m[1]}`); }
    });
  });
});

test.afterAll(() => proc?.kill());

// The static server has no /api/session, so Chrome logs that one 404 (same allowance as #/new in webfirst-routes.spec.mjs).
function watch(page, { staticServer }) {
  const errs = [];
  page.on("console", (m) => {
    if (m.type() !== "error") return;
    if (staticServer && /\/api\/session$/.test(m.location()?.url || "") && /404/.test(m.text())) return;
    errs.push(m.text());
  });
  page.on("pageerror", (e) => errs.push(String(e)));
  return errs;
}

const ring = (locator) => locator.evaluate((n) => { const s = getComputedStyle(n); return s.outlineStyle === "none" ? "none" : s.outlineWidth; });

for (const staticServer of [true, false]) {
  test.describe(staticServer ? "static server" : "robocoder serve", () => {
    test.use({ viewport: { width: 390, height: 844 } });
    const url = (hash) => `${staticServer ? "" : origin}${PAGE}${hash}`;

    test("placeholder pages ask for robocoder serve only when it is not running", async ({ page }) => {
      const errs = watch(page, { staticServer });
      for (const hash of SERVER_PAGES) {
        let answered = 0;
        const count = (r) => { if (r.url().endsWith("/api/session")) answered += 1; };
        page.on("response", count);
        await page.goto("about:blank");
        await page.goto(url(hash));
        const section = page.locator("#app .wf-placeholder");
        await expect(section.locator("h1"), hash).toBeFocused();
        if (!staticServer) await expect(section, hash).not.toContainText(NOTE);
        // Every page says it is not built yet instead of describing controls it does not have.
        await expect(section.locator(".wf-placeholder-body"), hash).toHaveText(/^This page will .+ Until then, /);
        if (staticServer) {
          await expect(section, hash).toContainText(NOTE);
        } else {
          await expect.poll(() => answered, hash).toBe(1);
          await page.waitForTimeout(100); // the note would be added right after the session reply
          await expect(section, hash).not.toContainText(NOTE);
        }
        expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth), hash).toBeLessThanOrEqual(0);
        page.off("response", count);
      }
      expect(errs).toEqual([]);
    });

    test("the start and tasks routes show their real pages, not a placeholder text", async ({ page }) => {
      const errs = watch(page, { staticServer });
      for (const [hash, readOnly, served] of BUILT_PAGES) {
        await page.goto("about:blank");
        await page.goto(url(hash));
        await expect(page.locator("#app"), hash).toContainText(staticServer ? readOnly : served);
        await expect(page.locator("#app"), hash).not.toContainText(/This page will|Until then/);
      }
      expect(errs).toEqual([]);
    });

    test("the heading takes focus on every route, with a ring only after keyboard navigation", async ({ page }) => {
      const errs = watch(page, { staticServer });
      const h1 = page.locator("#app h1");
      for (const hash of ["#/", "#/start", "#/new", "#/jobs", "#/tasks", "#/leaderboard", "#/run/wb-claude-arm"]) {
        await page.goto("about:blank");
        await page.goto(url(hash));
        await expect(h1, hash).toBeFocused();
        expect(await ring(h1), `${hash} on load`).toBe("none");
      }
      // Mouse navigation: focus moves, no ring.
      await page.locator("#nav-tasks").click();
      await expect(h1).toHaveText("Tasks");
      await expect(h1).toBeFocused();
      expect(await ring(h1), "after a click").toBe("none");
      // Keyboard: Tab rings the links and the button, Enter rings the next heading.
      await page.keyboard.press("Tab");
      const link = page.locator("#app a.btn.primary");
      await expect(link).toBeFocused();
      expect(await ring(link), "link after Tab").toBe("3px");
      await page.keyboard.press("Enter");
      await expect(h1).toHaveText("New task");
      await expect(h1).toBeFocused();
      expect(await ring(h1), "after Enter on a link").toBe("3px");
      // Clicking that same heading later is mouse use: no ring.
      await page.locator("#source").evaluate(() => document.activeElement.blur());
      await h1.click();
      await expect(h1).toBeFocused();
      expect(await ring(h1), "click on the heading itself").toBe("none");
      await page.locator(".brand").focus();
      await page.keyboard.press("Tab");
      const button = page.locator("#drawer-toggle");
      await expect(button).toBeFocused();
      expect(await ring(button), "button after Tab").toBe("3px");
      // Back to the mouse: the ring goes away again.
      await page.locator("#nav-tasks").click();
      await expect(h1).toHaveText("Tasks");
      await expect(h1).toBeFocused();
      expect(await ring(h1), "click after keyboard use").toBe("none");
      expect(errs).toEqual([]);
    });
  });
}

test("only routes without a page module have a placeholder text", async ({ page }) => {
  await page.goto(`${PAGE}#/`);
  const names = await page.evaluate(async () => {
    const { ROUTES } = await import("/web/pages/routes.js");
    return { both: ROUTES.filter((r) => r.load && r.placeholder).map((r) => r.name), placeholder: ROUTES.filter((r) => r.placeholder).map((r) => r.name) };
  });
  expect(names).toEqual({ both: [], placeholder: ["job", "eval", "suites", "integrity", "settings"] });
});

test("a page module that does not load gives an error, not a placeholder text", async ({ page }) => {
  await page.route(/\/pages\/(start|tasks)\.js$/, (r) => r.abort());
  for (const [hash] of BUILT_PAGES) {
    await page.goto("about:blank");
    await page.goto(`${PAGE}${hash}`);
    await expect(page.locator("#render-error"), hash).toContainText("Could not render");
    await expect(page.locator("#app .wf-placeholder"), hash).toHaveCount(0);
  }
});
