import { test, expect } from "@playwright/test";

// #13: no page-level horizontal overflow at phone width; wide tables/code scroll inside their own box.
const datasets = ["/web/fixtures/index.json", "/web/fixtures/cost-per-success.json", "/web/fixtures/anticheat.json", "/results/archive/public-dev-2026-12-13/index.json"];

test.describe("phone width", () => {
  test.use({ viewport: { width: 375, height: 740 } });
  for (const data of datasets) {
    test(`no horizontal page overflow: ${data}`, async ({ page }) => {
      const url = `/web/index.html?data=${encodeURIComponent(data)}`;
      await page.goto(url + "#/details");
      await expect(page.locator("#leaderboard tbody tr").first()).toBeVisible();
      const width = () => page.evaluate(() => document.documentElement.scrollWidth);
      expect(await width()).toBeLessThanOrEqual(376);
      const runs = await page.$$eval("a[href^='#/details/run/']", (as) => [...new Set(as.map((a) => a.getAttribute("href")))]);
      expect(runs.length).toBeGreaterThan(0);
      for (const run of runs.slice(0, 4)) {
        await page.goto(url + run);
        const buttons = page.locator(".attempts button");
        await expect(buttons.first()).toBeVisible();
        const n = await buttons.count();
        for (let i = 0; i < n; i++) {
          await buttons.nth(i).click();
          expect(await width(), `${run} attempt ${i + 1}`).toBeLessThanOrEqual(376);
        }
      }
    });
  }
});

// #14: the page declares an icon so Chrome does not request /favicon.ico (404 under the O5 allowlist).
test("no console errors and no favicon 404 on load", async ({ page }) => {
  const errors = [];
  page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
  await page.goto("/web/index.html" + "#/details");
  await expect(page.locator("#ranking-empty, #ranking tbody tr").first()).toBeVisible(); // the live board may have no rows
  await expect(page.locator("link[rel~='icon']")).toHaveCount(1);
  await page.waitForTimeout(500);
  expect(errors).toEqual([]);
});
