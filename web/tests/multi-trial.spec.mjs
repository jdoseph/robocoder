import { test, expect } from "@playwright/test";

const url = "/web/index.html?data=" + encodeURIComponent("/web/fixtures/multi-trial.json");

test("trials table shows n, pass@1 with Wilson CI and pass^k", async ({ page }) => {
  await page.goto(url + "#/details");
  await expect(page.locator("#trials thead th")).toHaveText(["Agent", "Task", "Trials", "pass@1 (95% CI)", "pass^k"]);
  const rows = page.locator("#trials tbody tr");
  await expect(rows).toHaveCount(3);
  const cells = async (i) => rows.nth(i).locator("td").allTextContents();
  // rows sort by agent label then task
  expect(await cells(0)).toEqual(["ace", "cartpole_balance", "5", "100% [57%, 100%]", "100%"]);
  // one lucky streak is not a score: 3/5 solves gives a wide interval and pass^5 = 0
  expect(await cells(1)).toEqual(["fresh (v2)", "cartpole_balance", "2", "100% [34%, 100%]", "-"]);
  expect(await cells(2)).toEqual(["lucky", "cartpole_balance", "5", "60% [23%, 88%]", "0%"]);
  await expect(page.locator("#trials-note")).toContainText("k = 5");
  await expect(page.locator("#trials-note")).toContainText("Wilson 95% interval");
});

test("the overall order counts missing trials as not solved, the pass rate does not", async ({ page }) => {
  await page.goto(url + "#/details");
  const rows = page.locator("#leaderboard tbody tr");
  await expect(rows.nth(0).locator("td").nth(0)).toHaveText("ace");
  await expect(rows.nth(0).locator("td").nth(4)).toHaveText("100%");
  await expect(rows.nth(2).locator("td").nth(0)).toHaveText("fresh (v2)");
  await expect(rows.nth(1).locator("td").nth(0)).toHaveText("lucky");
  await expect(rows.nth(1).locator("td").nth(1)).toHaveText("3 / 5");
  await expect(rows.nth(1).locator("td").nth(4)).toHaveText("60%");
});
