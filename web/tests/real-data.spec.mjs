import { test, expect } from "@playwright/test";
import { readFileSync } from "node:fs";

const index = JSON.parse(readFileSync(new URL("../../results/archive/public-dev-2026-12-13/index.json", import.meta.url), "utf8"));
const data = encodeURIComponent("../results/archive/public-dev-2026-12-13/index.json");
const url = `/web/index.html?data=${data}`;

test("archived real data: leaderboard, attempt 2 diff, failure reason, clip loads", async ({ page }) => {
  await page.goto(url + "#/details");
  const lb = page.locator("#leaderboard");
  for (const a of ["claude", "agy", "scripted"]) await expect(lb).toContainText(a);
  await expect(lb.locator("th", { hasText: "Held-out" })).toBeVisible();

  const run = index.find((r) => r.agent === "claude" && r.attempts.length >= 2)
    || index.find((r) => r.agent === "claude" && r.attempts.length >= 1);
  const n = run.attempts.length >= 2 ? 2 : 1;
  await page.goto(`${url}#/details/run/${encodeURIComponent(run.run_id)}`);
  await page.reload();

  await page.locator(`button[data-attempt="${n}"]`).click();
  await expect(page.locator("#diff")).toBeVisible();
  if (n === 2) await expect(page.locator("#diff .add, #diff .del").first()).toBeVisible();
  await expect(page.locator("#heldout")).toContainText("Held-out");

  if (n === 2) {
    await page.locator('button[data-attempt="1"]').click();
    await expect(page.locator("#failure")).toContainText(run.attempts[0].failure_reasons[0]);
    await page.locator('button[data-attempt="2"]').click();
  }
  const video = page.locator("video");
  await expect(video).toHaveAttribute("src", /results\/archive\/public-dev-2026-12-13\/clips\/.+\.mp4$/);
  await expect.poll(() => video.evaluate((v) => v.readyState), { timeout: 15000 }).toBeGreaterThanOrEqual(1);
});

test("rejects cross-origin data and tolerates bad hash", async ({ page }) => {
  await page.goto("/web/index.html?data=" + encodeURIComponent("https://example.com/x.json") + "#/details");
  await expect(page.locator(".error")).toContainText("same-origin");
  await page.goto(`${url}#/details/run/%E0%A4%A`);
  await expect(page.locator("#app")).toContainText("No run");
});
