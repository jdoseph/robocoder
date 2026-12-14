import { test, expect } from "@playwright/test";

const url = "/web/index.html?data=" + encodeURIComponent("/web/fixtures/cost-per-success.json");

test("leaderboard shows cost / solve and tokens / solve, honest about unknowns", async ({ page }) => {
  await page.goto(url + "#/details");
  await expect(page.locator("#leaderboard thead th")).toHaveText([
    "Agent", "Trials solved", "Incomplete", "Agent errors", "Pass rate", "Mean attempts", "Median wall", "Tokens", "Cost",
    "Cost / solve", "Tokens / solve", "Held-out", "Partial credit", "Leak flags",
  ]);
  const rows = page.locator("#leaderboard tbody tr");
  const byAgent = {};
  for (const r of await rows.all()) {
    const c = await r.locator("td").allTextContents();
    byAgent[c[0]] = c.slice(9, 11);
  }
  // spend counts the failed run, the incomplete run and the agent_error record: $0.50 / 1 solve
  expect(byAgent.costed).toEqual(["$0.50", "515"]);
  // one record lacks cost: never a partial total (tokens are all known: 150+100+... )
  expect(byAgent.partial).toEqual(["unknown", "250"]);
  expect(byAgent.tokensonly).toEqual(["unknown", "1,234"]);
  expect(byAgent.nousage).toEqual(["unknown", "unknown"]);
  expect(byAgent.zerosolve).toEqual(["no solves", "no solves"]);
  // 1.01 / 2 = 0.505 -> $0.51 (half up); 3 tokens / 2 = 1.5 -> 2
  expect(byAgent.tie).toEqual(["$0.51", "2"]);
});
