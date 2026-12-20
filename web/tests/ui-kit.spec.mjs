import { test, expect } from "@playwright/test";
import { spawn } from "node:child_process";
import { resolve } from "node:path";

const FIXTURE = "/web/fixtures/ui-kit.html";

function watch(page) {
  const errs = [];
  page.on("console", (m) => { if (m.type() === "error") errs.push(`console: ${m.text()}`); });
  page.on("pageerror", (e) => errs.push(`pageerror: ${e}`));
  page.on("requestfailed", (r) => errs.push(`failed: ${r.url()}`));
  return errs;
}

async function assertKitBehavior(page, url, vp) {
  await page.setViewportSize(vp);
  const errs = watch(page);
  await page.goto(url);

  // Zero inline style attributes anywhere on the page (strict CSP / W0b acceptance).
  await expect(page.locator("[style]")).toHaveCount(0);

  // 1. emptyState(): heading, body, server notice, primary action works via keyboard.
  await expect(page.locator("#demo-empty h2")).toHaveText("No jobs yet");
  await expect(page.locator("#demo-empty")).toContainText("robocoder serve");
  await page.locator("#empty-primary").focus();
  await page.keyboard.press("Enter");
  await expect(page.locator("#empty-action-count")).toHaveText("1");

  // 2. errorSummary(): submitting invalid form focuses summary, links to bad fields, matches inline messages, no hash jump.
  await expect(page.locator("#demo-errors")).toBeHidden();
  await page.locator("#demo-submit").focus();
  await page.keyboard.press("Enter");
  const summary = page.locator("#demo-errors");
  await expect(summary).toBeVisible();
  await expect(summary).toHaveAttribute("role", "alert");
  await expect(summary).toBeFocused();
  const links = summary.locator("a");
  await expect(links).toHaveCount(2);
  await expect(links.nth(0)).toHaveAttribute("href", "#field-model");
  await expect(links.nth(0)).toHaveText("Enter a model name.");
  await expect(links.nth(1)).toHaveAttribute("href", "#field-key");
  await expect(links.nth(1)).toHaveText("Paste your API key.");

  // Inline messages match summary wording and bind via aria-invalid / aria-describedby (P7).
  await expect(page.locator("#field-model")).toHaveAttribute("aria-invalid", "true");
  await expect(page.locator("#field-model-error")).toHaveText("Enter a model name.");
  await expect(page.locator("#field-key")).toHaveAttribute("aria-invalid", "true");
  await expect(page.locator("#field-key-error")).toHaveText("Paste your API key.");

  // Keyboard-only path from error summary link moves focus directly to the field without changing hash.
  const hashBefore = await page.evaluate(() => location.hash);
  await page.keyboard.press("Tab");
  await expect(links.nth(0)).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.locator("#field-model")).toBeFocused();
  expect(await page.evaluate(() => location.hash)).toBe(hashBefore);

  // Fill fields and resubmit: summary clears, aria-invalid removed, secret key never echoed.
  const SECRET = "sk-test-secret-canary-999";
  await page.locator("#field-model").fill("claude-test");
  await page.locator("#field-key").fill(SECRET);
  await page.locator("#demo-submit").click();
  await expect(summary).toBeHidden();
  await expect(page.locator("#field-model")).not.toHaveAttribute("aria-invalid", "true");
  await expect(page.locator("#field-model-error")).toHaveCount(0);
  expect(await page.locator("body").textContent()).not.toContain(SECRET);

  // 3. statusLine(): role="status" updates text in place without stealing focus (P8).
  const status = page.locator("#demo-status");
  await expect(status).toHaveAttribute("role", "status");
  await expect(status).toContainText("Form accepted");
  const tick = page.locator("#btn-tick");
  await tick.focus();
  await page.keyboard.press("Enter");
  await expect(status).toContainText("Running attempt 1 of 5");
  await expect(status).toContainText("Evaluating seed 1 of 3");
  await expect(tick).toBeFocused(); // focus must not move on live status update

  // No horizontal overflow at this viewport and still zero inline styles after interactions.
  expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
  await expect(page.locator("[style]")).toHaveCount(0);
  expect(errs).toEqual([]);
}

test.describe("W0b UI kit under web/server.mjs", () => {
  for (const vp of [{ width: 1440, height: 900 }, { width: 390, height: 844 }]) {
    test(`emptyState, errorSummary, statusLine (${vp.width}px)`, async ({ page }) => {
      await assertKitBehavior(page, FIXTURE, vp);
    });
  }

  test("prefers-reduced-motion: reduce keeps UI kit functional with zero console errors", async ({ page }) => {
    await page.emulateMedia({ reducedMotion: "reduce" });
    await assertKitBehavior(page, FIXTURE, { width: 390, height: 844 });
  });
});

test.describe("W0b UI kit under robocoder serve", () => {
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
      const timer = setTimeout(() => fail(new Error("serve did not start: " + out)), 30000);
      proc.on("exit", (c) => fail(new Error("serve exited " + c + ": " + out)));
      for (const s of [proc.stdout, proc.stderr]) s.on("data", (d) => {
        out += d;
        const m = out.match(/http:\/\/127\.0\.0\.1:(\d+)\//);
        if (m) { clearTimeout(timer); ok(`http://127.0.0.1:${m[1]}`); }
      });
    });
  });

  test.afterAll(() => proc?.kill());

  for (const vp of [{ width: 1440, height: 900 }, { width: 390, height: 844 }]) {
    test(`UI kit under robocoder serve with strict CSP (${vp.width}px, reduced motion)`, async ({ page }) => {
      await page.emulateMedia({ reducedMotion: "reduce" });
      await assertKitBehavior(page, `${origin}${FIXTURE}`, vp);
    });
  }
});
