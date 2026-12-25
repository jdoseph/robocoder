// A new page moves the focus to its heading, unless the user moved the focus while the page was loading.
import { test, expect } from "@playwright/test";

const at = (hash) => `/web/index.html?data=${encodeURIComponent("/web/fixtures/workbench.json")}${hash}`;
const current = (page) => page.locator('nav[aria-label="Main"] a[aria-current="page"]');
const h1 = (page) => page.locator("#app h1");
const headingFocuses = (page) => page.evaluate(() => window.headingFocuses);

// Holds the answer to `glob` until the returned function is called.
async function hold(page, glob) {
  let release;
  const released = new Promise((r) => { release = r; });
  await page.route(glob, async (r) => { await released; await r.continue(); });
  return release;
}

async function tabToJobs(page) {
  for (let i = 0; i < 3; i++) await page.keyboard.press("Tab"); // the brand link, Runs, Jobs
  await expect(page.locator("#nav-jobs")).toBeFocused();
}

test.beforeEach(({ page }) => page.addInitScript(() => {
  window.headingFocuses = window.hashchanges = 0;
  addEventListener("hashchange", () => { window.hashchanges++; });
  addEventListener("focusin", (e) => { if (e.target.matches("h1")) window.headingFocuses++; });
}));

test("first load: Tab pressed while workbench.js loads keeps its focus", async ({ page }) => {
  const release = await hold(page, "**/web/workbench.js");
  await page.goto(at("#/leaderboard"));
  await expect(current(page)).toHaveText(["Leaderboard"]);
  await tabToJobs(page);
  release();
  await expect(h1(page)).toHaveText("Leaderboard");
  await expect(page.locator("#nav-jobs")).toBeFocused();
  expect(await headingFocuses(page)).toBe(0);
});

test("later navigation: Tab pressed while the page loads keeps its focus", async ({ page }) => {
  await page.goto(at("#/leaderboard"));
  await expect(h1(page)).toBeFocused();
  const release = await hold(page, "**/web/pages/jobs.js");
  await page.locator("#nav-jobs").click();
  await expect(current(page)).toHaveText(["Jobs"]);
  await page.keyboard.press("Tab");
  await expect(page.locator("#nav-leaderboard")).toBeFocused();
  release();
  await expect(h1(page)).toHaveText("Jobs");
  await expect(page.locator("#nav-leaderboard")).toBeFocused();
  expect(await headingFocuses(page)).toBe(1); // the first page only
});

test("a slow page still moves the focus from the link that opened it to its heading", async ({ page }) => {
  await page.goto(at("#/leaderboard"));
  await expect(h1(page)).toBeFocused();
  const release = await hold(page, "**/web/pages/jobs.js");
  await page.locator("#nav-jobs").click();
  await expect(current(page)).toHaveText(["Jobs"]);
  await expect(page.locator("#nav-jobs")).toBeFocused();
  release();
  await expect(h1(page)).toHaveText("Jobs");
  await expect(h1(page)).toBeFocused();
});

test("a link opened while the results load moves the focus to the heading of its page", async ({ page }) => {
  const release = await hold(page, "**/web/fixtures/workbench.json");
  await page.goto(at("#/leaderboard"));
  await tabToJobs(page);
  await page.keyboard.press("Enter");
  await page.waitForFunction(() => window.hashchanges === 1); // the event comes a little after the new URL
  release();
  await expect(h1(page)).toHaveText("Jobs");
  await expect(h1(page)).toBeFocused();
});

test("a link opened while the results load: Tab pressed after it keeps its focus", async ({ page }) => {
  const release = await hold(page, "**/web/fixtures/workbench.json");
  await page.goto(at("#/leaderboard"));
  await tabToJobs(page);
  await page.keyboard.press("Enter");
  await page.waitForFunction(() => window.hashchanges === 1); // the event comes a little after the new URL
  await page.keyboard.press("Tab");
  await expect(page.locator("#nav-leaderboard")).toBeFocused();
  release();
  await expect(h1(page)).toHaveText("Jobs");
  await expect(page.locator("#nav-leaderboard")).toBeFocused();
  expect(await headingFocuses(page)).toBe(0);
});
