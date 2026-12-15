import { test, expect } from "@playwright/test";

// QA sweep 2026-12-15 (lane qasweep). test.fail() = strict expected failure: it starts failing (reported as
// "expected to fail but passed") once the bug is fixed, so the fixer deletes the marker.
test.describe("workbench at phone width", () => {
  test.use({ viewport: { width: 390, height: 844 } });
  test("workbench #/leaderboard has no page-level horizontal overflow (the Agents table sits in its own scroll box)", async ({ page }) => {
    test.fail(true, "#102 QA sweep: #agents is 676 px wide at 390 px and widens the page");
    await page.goto("/web/index.html#/leaderboard");
    await expect(page.locator("#agents tbody tr").first()).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(391);
  });
});
