// The Jobs link in the header (web/index.html, NAV_ENTRIES in web/pages/routes.js).
import { test, expect } from "@playwright/test";

const at = (hash) => `/web/index.html?data=${encodeURIComponent("/web/fixtures/workbench.json")}${hash}`;
const nav = (page) => page.locator('nav[aria-label="Main"]');
const current = (page) => nav(page).locator('a[aria-current="page"]');

test("Jobs sits after Runs and opens #/jobs", async ({ page }) => {
  await page.goto(at("#/tasks"));
  await expect(nav(page).locator("a")).toHaveText(["Runs", "Jobs", "Leaderboard", "Tasks"]);
  await expect(current(page)).toHaveText(["Tasks"]);
  await nav(page).getByRole("link", { name: "Jobs", exact: true }).click();
  await expect(page).toHaveURL(/#\/jobs$/);
  await expect(page.locator("#app h1")).toHaveText("Jobs");
  await expect(current(page)).toHaveText(["Jobs"]);
});

test("Jobs is the current entry on #/jobs and #/job/<id> only", async ({ page }) => {
  await page.goto(at("#/jobs"));
  for (const [hash, entries] of [
    ["#/jobs", ["Jobs"]], ["#/leaderboard", ["Leaderboard"]], ["#/job/abc", ["Jobs"]], ["#/tasks", ["Tasks"]],
    ["#/jobs", ["Jobs"]], ["#/", ["Runs"]], ["#/jobs", ["Jobs"]], ["#/new", []], ["#/jobs", ["Jobs"]], ["#/nope", []],
  ]) {
    await page.evaluate((h) => { location.hash = h; }, hash);
    await expect(current(page), hash).toHaveText(entries);
  }
});

test("keyboard: Tab goes from Runs to Jobs, Enter opens it and focus moves to the heading", async ({ page }) => {
  await page.goto(at("#/leaderboard"));
  await expect(current(page)).toHaveText(["Leaderboard"]);
  // The link is marked before the page is built; the heading takes the focus after that (#133).
  await expect(page.locator("#app h1")).toBeFocused();
  await page.locator("#nav-runs").focus();
  await page.keyboard.press("Tab");
  await expect(page.locator("#nav-jobs")).toBeFocused();
  await expect(page.locator("#nav-jobs")).toHaveCSS("outline-style", "solid");
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/#\/jobs$/);
  await expect(page.locator("#app h1")).toBeFocused();
  await expect(current(page)).toHaveText(["Jobs"]);
});

for (const width of [390, 320]) {
  test(`${width}px: the nav is one row inside the page, under the brand; no Run list button (#145)`, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    await page.goto(at("#/jobs"));
    await expect(current(page)).toHaveText(["Jobs"]);
    await expect(page.locator("#drawer-toggle")).toBeHidden();
    const links = await nav(page).locator("a").evaluateAll((as) => as.map((a) => a.getBoundingClientRect().toJSON()));
    expect(links).toHaveLength(4);
    expect(new Set(links.map((b) => b.top)).size).toBe(1);
    for (const [i, b] of links.entries()) {
      expect(b.left).toBeGreaterThanOrEqual(i ? links[i - 1].right : 0);
      expect(b.right).toBeLessThanOrEqual(width);
    }
    const brand = await page.locator(".brand").boundingBox();
    expect(links[0].top).toBeGreaterThanOrEqual(brand.y + brand.height);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    await page.locator("#nav-jobs").click();
    await expect(page).toHaveURL(/#\/jobs$/);
  });
}

test("701px, just above the phone layout: the header does not scroll the page sideways", async ({ page }) => {
  await page.setViewportSize({ width: 701, height: 844 });
  await page.goto(at("#/jobs"));
  await expect(current(page)).toHaveText(["Jobs"]);
  await expect(page.locator("#source")).toHaveText("fixture data");
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(701);
});

test("390px with real results: New run stays on the nav's row", async ({ page }) => {
  // Real results have no "fixture data" label in the header.
  await page.route("**/web/fixtures/workbench.json", async (r) => {
    const body = await (await r.fetch()).text();
    await r.fulfill({ contentType: "application/json", body: body.replace(/"fixture":\s*true/g, '"fixture": false') });
  });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(at("#/jobs"));
  await expect(current(page)).toHaveText(["Jobs"]);
  await expect(page.locator("#source")).toBeEmpty();
  const [n, b] = [await nav(page).boundingBox(), await page.locator("#new-run").boundingBox()];
  expect(b.x).toBeGreaterThanOrEqual(n.x + n.width);
  expect(b.y).toBeLessThan(n.y + n.height);
});
