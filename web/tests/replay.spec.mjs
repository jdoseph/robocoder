import { test, expect } from "@playwright/test";

test("replay badge: verified (green), diverged (red) at step, no data (grey), absent when unchecked", async ({ page }) => {
  await page.goto("/web/index.html?data=" + encodeURIComponent("/web/fixtures/replay.json") + "#/details/run/fixture-replay");
  const badge = page.locator("#replay-badge");
  await expect(badge).toHaveText("replay verified (bit-exact)");
  await expect(badge).toHaveClass(/replay-ok/);
  await page.locator('button[data-attempt="2"]').click();
  await expect(badge).toHaveText("diverged at step 40");
  await expect(badge).toHaveClass(/replay-bad/);
  await page.locator('button[data-attempt="3"]').click();
  await expect(badge).toHaveText("no replay data");
  await expect(badge).toHaveClass(/replay-na/);
  await page.locator('button[data-attempt="4"]').click();
  await expect(page.locator("#replay-badge")).toHaveCount(0);
});
