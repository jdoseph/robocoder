import { test, expect } from "@playwright/test";

// QA sweep 2026-12-15 (lane qasweep). Other strict-xfail repros (test.fail) belong here; the fixer deletes the marker.
test.describe("workbench at phone width", () => {
  test.use({ viewport: { width: 390, height: 844 } });
  test("workbench #/leaderboard has no page-level horizontal overflow (the Agents and By task tables sit in their own scroll boxes)", async ({ page }) => {
    await page.goto(`/web/index.html?data=${encodeURIComponent("/results/archive/public-dev-2026-12-13/index.json")}#/leaderboard`);
    await expect(page.locator("#agents tbody tr").first()).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(391);
    for (const id of ["#agents", "#bytask"]) {
      const box = page.locator(id).locator("xpath=ancestor::*[contains(@class,'scroller')][1]");
      await expect(box, id).toHaveCount(1);
      const m = await box.evaluate((e) => ({ ox: getComputedStyle(e).overflowX, sw: e.scrollWidth, cw: e.clientWidth }));
      expect(m.ox, id).toBe("auto");
      expect(m.sw, id).toBeGreaterThan(m.cw); // the table really scrolls inside its box (#102)
    }
  });
  test("the header names the run list button and the Runs tab differently (#102)", async ({ page }) => {
    await page.goto(`/web/index.html?data=${encodeURIComponent("/web/fixtures/workbench.json")}#/`);
    const top = page.locator("#top");
    await expect(top.getByRole("button", { name: "Run list", exact: true })).toBeVisible();
    await expect(top.getByText("Runs", { exact: true })).toHaveCount(1);
    await expect(top.getByRole("link", { name: "Runs", exact: true })).toBeVisible();
  });
  for (const [data, run, words] of [["cost-per-success", "costed-1", "1 attempt"], ["index", "fixture-claude-cartpole", "2 attempts"]]) {
    test(`the run view of ${run} reads "${words}" (#102)`, async ({ page }) => {
      await page.goto(`/web/index.html?data=${encodeURIComponent(`/web/fixtures/${data}.json`)}#/details/run/${run}`);
      await expect(page.locator("#app p.muted.num").first()).toContainText(`· ${words} ·`);
    });
  }
});
