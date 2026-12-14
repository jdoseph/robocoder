import { test, expect } from "@playwright/test";

const url = "/web/index.html?data=" + encodeURIComponent("/web/fixtures/partial-credit.json");

test("leaderboard shows partial credit column after Held-out with '-' when unscored", async ({ page }) => {
  await page.goto(url + "#/details");
  await expect(page.locator("#leaderboard thead th")).toHaveText([
    "Agent", "Trials solved", "Incomplete", "Agent errors", "Pass rate", "Mean attempts", "Median wall", "Tokens", "Cost",
    "Cost / solve", "Tokens / solve", "Held-out", "Partial credit", "Leak flags",
  ]);
  const rows = page.locator("#leaderboard tbody tr");
  const order = [];
  const byAgent = {};
  for (const r of await rows.all()) {
    const c = await r.locator("td").allTextContents();
    order.push(c[0]);
    byAgent[c[0]] = { passRate: c[4], partialCredit: c[12] };
  }
  // Headline ranking stays pass rate (partial credit is secondary only)
  expect(order).toEqual(["unscored", "winner", "high_partial", "mixed_tie", "incomplete_only"]);
  expect(byAgent.unscored).toEqual({ passRate: "100%", partialCredit: "-" });
  // winner: cartpole mean=(1.0+0.2)/2=0.6 (incomplete 0.99 ignored), arm_reach=0.4 -> 50%
  expect(byAgent.winner).toEqual({ passRate: "25%", partialCredit: "50%" });
  expect(byAgent.high_partial).toEqual({ passRate: "0%", partialCredit: "90%" });
  // mixed_tie: 0.505 -> 51% half-up; unscored trials ignored
  expect(byAgent.mixed_tie).toEqual({ passRate: "0%", partialCredit: "51%" });
  expect(byAgent.incomplete_only).toEqual({ passRate: "-", partialCredit: "-" });

  // Run viewer shows partial credit on header, attempt rows, and attempt detail
  await page.goto(`${url}#/details/run/winner-cp-1`);
  await expect(page.locator("#app .doc > p.muted.num")).toContainText("partial credit 100%");
  await expect(page.locator('button[data-attempt="1"]')).toContainText("35%");
  await expect(page.locator('button[data-attempt="2"]')).toContainText("100%");
  await expect(page.locator("#partial-credit")).toHaveText("Partial credit: 35%");
  await page.locator('button[data-attempt="2"]').click();
  await expect(page.locator("#partial-credit")).toHaveText("Partial credit: 100%");

  // Unscored run omits #partial-credit
  await page.goto(`${url}#/details/run/unscored-1`);
  await expect(page.locator("#partial-credit")).toHaveCount(0);
});

test("out-of-range scores are clamped to [0, 1] by the viewer", async ({ page }) => {
  const oob = "/web/index.html?data=" + encodeURIComponent("/web/fixtures/partial-credit-oob.json");
  await page.goto(`${oob}#/details/run/oob-1`);
  await expect(page.locator("#app .doc > p.muted.num")).toContainText("partial credit 100%");
  await expect(page.locator('button[data-attempt="1"]')).toContainText("0%");
  await expect(page.locator('button[data-attempt="2"]')).toContainText("100%");
  await expect(page.locator("#partial-credit")).toHaveText("Partial credit: 0%");
  await page.goto(oob + "#/details");
  await expect(page.locator("#leaderboard tbody td.partial-credit")).toHaveText(["100%"]);
});
