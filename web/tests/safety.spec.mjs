import { test, expect } from "@playwright/test";

test("run page shows a compact safety line only when the attempt has one", async ({ page }) => {
  await page.goto("/web/index.html?data=" + encodeURIComponent("/web/fixtures/safety.json") + "#/details/run/fixture-safety");
  const line = page.locator("#safety");
  await expect(line).toHaveText("Safety envelope: 10.0% of steps clamped · tripped: safety_vel_limit");
  await page.locator('button[data-attempt="2"]').click();
  await expect(line).toHaveText("Safety envelope: 4.0% of steps clamped");
  await page.locator('button[data-attempt="3"]').click();
  await expect(page.locator("#safety")).toHaveCount(0);
  await expect(page.locator("#failure, #heldout")).toHaveCount(2);
});

test("legacy attempts without safety render no 'null' text", async ({ page }) => {
  await page.goto("/web/index.html?data=" + encodeURIComponent("/web/fixtures/index.json") + "#/details/run/fixture-claude-cartpole");
  await expect(page.locator("#detail")).toBeVisible();
  await page.locator('button[data-attempt="1"]').click();
  await expect(page.locator("#safety")).toHaveCount(0);
  expect(await page.locator("#detail").innerText()).not.toContain("null");
});
