import { test, expect } from "@playwright/test";

test("anti-cheat badge: clean (green), suspicious (amber + findings), cheat (red + line numbers), absent on legacy", async ({ page }) => {
  await page.goto("/web/index.html?data=" + encodeURIComponent("/web/fixtures/anticheat.json") + "#/run/fixture-anticheat");

  const badge = page.locator("#anticheat-badge");
  await expect(badge).toHaveText("anti-cheat: clean");
  await expect(badge).toHaveClass(/ac-clean/);
  await expect(page.locator("#anticheat-findings")).toHaveCount(0);

  await page.locator('button[data-attempt="2"]').click();
  await expect(badge).toHaveText("anti-cheat: suspicious");
  await expect(badge).toHaveClass(/ac-suspicious/);
  const suspItems = page.locator("#anticheat-findings li");
  await expect(suspItems).toHaveCount(1);
  await expect(suspItems.first()).toContainText("line 2");
  await expect(suspItems.first()).toContainText("env_probe");

  await page.locator('button[data-attempt="3"]').click();
  await expect(badge).toHaveText("anti-cheat: cheat");
  await expect(badge).toHaveClass(/ac-cheat/);
  const cheatItems = page.locator("#anticheat-findings li");
  await expect(cheatItems).toHaveCount(2);
  await expect(cheatItems.nth(0)).toContainText("line 1");
  await expect(cheatItems.nth(0)).toContainText("blocked_import");
  await expect(cheatItems.nth(1)).toContainText("line 3");
  await expect(cheatItems.nth(1)).toContainText("seed_branching");

  await page.locator('button[data-attempt="4"]').click();
  await expect(page.locator("#anticheat")).toHaveCount(0);
  expect(await page.locator("#detail").innerText()).not.toContain("null");
});

test("legacy fixture without anti_cheat renders no badge and no null text", async ({ page }) => {
  await page.goto("/web/index.html?data=" + encodeURIComponent("/web/fixtures/index.json") + "#/run/fixture-claude-cartpole");
  await expect(page.locator("#detail")).toBeVisible();
  await expect(page.locator("#anticheat")).toHaveCount(0);
  expect(await page.locator("#detail").innerText()).not.toContain("null");
});
