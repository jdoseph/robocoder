import { test, expect } from "@playwright/test";

const url = "/web/index.html?data=" + encodeURIComponent("/web/fixtures/duplicate-runid.json");

test("duplicate run_id entries are counted once and noted", async ({ page }) => {
  await page.goto(url + "#/details");
  const row = page.locator("#leaderboard tbody tr").first();
  // dup-1 (first wins, solved) + uniq-2 = 2 trials, both solved; the failed duplicate is ignored
  await expect(row.locator("td").nth(1)).toHaveText("2 / 2");
  await expect(page.locator("#dup-note")).toHaveText("1 duplicate run(s) ignored");
  await expect(page.locator("#dup-note")).toHaveClass(/muted/);
});

test("no note without duplicates", async ({ page }) => {
  await page.goto("/web/index.html?data=" + encodeURIComponent("/web/fixtures/multi-trial.json") + "#/details");
  await expect(page.locator("#leaderboard")).toBeVisible();
  await expect(page.locator("#dup-note")).toHaveCount(0);
});
