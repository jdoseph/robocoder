import { test, expect } from "@playwright/test";

const data = process.env.RESULTS || "/web/fixtures/index.json";
const url = `/web/index.html?data=${encodeURIComponent(data)}`;

test("leaderboard to run to attempt 2", async ({ page }) => {
  await page.goto(url);
  await expect(page.locator("#leaderboard tbody tr")).toHaveCount(2);
  await expect(page.locator("#matrix")).toContainText("cartpole_balance");

  await page.locator("#matrix a", { hasText: "✓ 2 att" }).click();
  await expect(page).toHaveURL(/#\/run\/fixture-claude-cartpole/);
  await expect(page.locator(".attempts button")).toHaveCount(2);

  await page.locator('button[data-attempt="2"]').click();
  await expect(page.locator("#diff .add")).toContainText("pole_angle");
  await expect(page.locator("#diff .del")).toContainText("return [0.0]");
  await expect(page.locator("video")).toHaveAttribute("src", /cartpole_2\.mp4$/);

  await page.locator('button[data-attempt="1"]').click();
  await expect(page.locator("#failure")).toContainText("pole_fell");
  await expect(page.locator("#failure")).toContainText("0.41 rad");
});
