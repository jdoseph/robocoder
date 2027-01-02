import { test, expect } from "@playwright/test";
import { alphas, box, NO_BOX } from "./support/pictures.mjs";

const DOCS = "/docs/index.html";
const APP = `/web/index.html?data=${encodeURIComponent("/web/fixtures/workbench.json")}#/`;
// These tests are not about the 3D foreman. Without a GPU, loading it blocks the page for seconds, so key presses and checks time out (#118, #119).
// Reduced motion keeps his PNG; foreman3d.spec.mjs tests the 3D one.
test.use({ contextOptions: { reducedMotion: "reduce" } });
const pageWidth = (page) => page.evaluate(() => document.documentElement.scrollWidth);

for (const width of [390, 375, 320]) {
  test.describe(`docs page at ${width}px`, () => {
    test.use({ viewport: { width, height: 780 }, isMobile: true, hasTouch: true });
    test("the page never scrolls sideways; every wide table scrolls in its own region", async ({ page }) => {
      await page.goto(DOCS);
      expect(await page.evaluate(() => innerWidth)).toBe(width);
      expect(await pageWidth(page)).toBeLessThanOrEqual(width);
      const tables = await page.locator("table").count();
      expect(tables).toBeGreaterThanOrEqual(2); // Overall and Per task; Trials is there only when the board has rows
      await expect(page.locator("[role=region] > table")).toHaveCount(tables);
      const overall = page.getByRole("region", { name: "Overall table" });
      expect(await overall.evaluate((e) => e.scrollWidth - e.clientWidth)).toBeGreaterThan(100);
    });
  });
}

// Checks the room, not the overflow: a new round may add longer labels. Today's 14 columns need about 1100 px.
test("on a desktop the tables get room for every Overall column", async ({ page }) => {
  await page.goto(DOCS);
  expect(await page.getByRole("region", { name: "Overall table" }).evaluate((e) => e.clientWidth)).toBeGreaterThanOrEqual(1120);
});

test("a keyboard user can focus the Overall table, see the focus and scroll to its last column", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 780 });
  await page.goto(DOCS);
  const region = page.getByRole("region", { name: "Overall table" });
  await page.getByRole("link", { name: "runs.csv" }).focus();
  await page.keyboard.press("Tab");
  await expect(region).toBeFocused();
  expect(await region.evaluate((e) => getComputedStyle(e).outlineStyle)).not.toBe("none");
  await page.keyboard.press("ArrowRight");
  await expect.poll(() => region.evaluate((e) => e.scrollLeft)).toBeGreaterThan(0);
  expect(await page.evaluate(() => scrollX)).toBe(0);
});

for (const [name, url] of [["docs page", DOCS], ["web app", APP]]) {
  test(`${name}: the foreman icons load and nothing is missing`, async ({ page, request }) => {
    const bad = [];
    page.on("response", (r) => { if (r.status() >= 400) bad.push(r.url()); });
    page.on("console", (m) => { if (m.type() === "error") bad.push(m.text()); });
    await page.goto(url);
    for (const [rel, size] of [["icon", 32], ["apple-touch-icon", 180]]) {
      const href = await page.locator(`link[rel="${rel}"]`).evaluate((l) => l.href);
      expect(href).toContain(`/web/mascot/favicon-${size}.png`);
      const res = await request.get(href);
      expect(res.status()).toBe(200);
      expect(res.headers()["content-type"]).toBe("image/png");
    }
    await page.waitForLoadState("networkidle");
    expect(bad).toEqual([]);
  });
}

for (const width of [1280, 390, 320]) {
  test(`web app at ${width}px: the brand shows the foreman head and still fits`, async ({ page }) => {
    await page.setViewportSize({ width, height: 800 });
    await page.goto(APP);
    const brand = page.locator("a.brand");
    await expect(brand).toHaveText("robocoder");
    const head = brand.locator("img");
    await expect(head).toHaveAttribute("alt", "");
    await expect.poll(() => head.evaluate((i) => i.naturalWidth)).toBe(56); // sharp on a 2x screen
    expect(await box(brand.locator(".mark"))).toEqual(NO_BOX);
    expect(await alphas(head)).toEqual([0, 0, 0, 0, 255]);
    expect(await head.boundingBox()).toMatchObject({ width: 28, height: 28 });
    expect(await pageWidth(page)).toBeLessThanOrEqual(width);
  });
}
