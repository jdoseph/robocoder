import { test, expect } from "@playwright/test";

const data = process.env.RESULTS || "/web/fixtures/index.json";
const url = `/web/index.html?data=${encodeURIComponent(data)}`;

test("leaderboard to run to attempt 2", async ({ page }) => {
  await page.goto(url + "#/details");
  await expect(page.locator("#leaderboard tbody tr")).toHaveCount(2);
  await expect(page.locator("#matrix")).toContainText("cartpole_balance");

  await page.locator("#matrix a", { hasText: "✓ 2 att" }).click();
  await expect(page).toHaveURL(/#\/details\/run\/fixture-claude-cartpole/);
  await expect(page.locator(".attempts button")).toHaveCount(2);

  await page.locator('button[data-attempt="2"]').click();
  await expect(page.locator("#diff .add")).toContainText("pole_angle");
  await expect(page.locator("#diff .del")).toContainText("return [0.0]");
  await expect(page.locator("video")).toHaveAttribute("src", /cartpole_2\.mp4$/);
  await expect(page.locator(".clip-seed")).toHaveText("clip: seed 0 (passed)");

  await page.locator('button[data-attempt="1"]').click();
  await expect(page.locator("#failure")).toContainText("pole_fell");
  await expect(page.locator(".clip-seed")).toHaveText("clip: seed 1 (failed)");
  await expect(page.locator("#failure")).toContainText("0.41 rad");
});

test("fixture run pages make no failed requests", async ({ page }) => {
  const failed = [];
  page.on("response", (res) => {
    if (res.status() >= 400) failed.push(`${res.status()} ${res.url()}`);
  });
  page.on("requestfailed", (req) => {
    failed.push(`FAILED ${req.url()}`);
  });

  await page.goto(url + "#/details");
  await expect(page.locator("#leaderboard tbody tr")).toHaveCount(2);

  for (const runId of ["fixture-claude-cartpole", "fixture-scripted-arm"]) {
    await page.goto(`${url}#/details/run/${runId}`);
    const buttons = page.locator(".attempts button");
    const count = await buttons.count();
    expect(count).toBeGreaterThan(0);
    for (let i = 1; i <= count; i++) {
      await page.locator(`button[data-attempt="${i}"]`).click();
      const video = page.locator("video");
      if (await video.count()) {
        await video.evaluate((v) =>
          v.readyState >= 1 || v.error
            ? null
            : new Promise((resolve) => {
                v.addEventListener("loadedmetadata", () => resolve(), { once: true });
                v.addEventListener("error", () => resolve(), { once: true });
              }),
        );
        expect(await video.evaluate((v) => v.readyState)).toBeGreaterThanOrEqual(1);
      }
    }
  }
  expect(failed).toEqual([]);
});
