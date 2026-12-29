import { test, expect } from "@playwright/test";

// A browser with WebGL switched off (its own file: launch options are per worker).
test.use({ launchOptions: { args: ["--disable-3d-apis"] }, viewport: { width: 1440, height: 900 } });

for (const [name, url, sel] of [["docs hero", "/docs/index.html", "#hero-foreman"], ["workbench home", `/web/index.html?data=${encodeURIComponent("/web/fixtures/workbench.json")}#/`, "#home-foreman"], ["run page", `/web/index.html?data=${encodeURIComponent("/web/fixtures/workbench.json")}#/run/wb-claude-cartpole`, "#home-foreman"]]) {
  test(`${name}: without WebGL the PNG stays, three.js is not downloaded and the console is clean`, async ({ page }) => {
    const errs = [], three = [];
    page.on("console", (m) => { if (m.type() === "error") errs.push(m.text()); });
    page.on("pageerror", (e) => errs.push(String(e)));
    page.on("request", (r) => { if (r.url().includes("/vendor/three/")) three.push(r.url()); });
    await page.goto(url);
    expect(await page.evaluate(() => document.createElement("canvas").getContext("webgl2"))).toBeNull();
    await page.waitForLoadState("networkidle");
    await expect(page.locator(sel)).toHaveAttribute("data-view", "png");
    await expect(page.locator(`${sel} img`)).toBeVisible();
    expect(await page.locator(`${sel} img`).evaluate((i) => i.naturalWidth)).toBe(sel === "#home-foreman" ? 400 : 1024);
    await expect(page.locator(`${sel} canvas`)).toHaveCount(0);
    expect(three).toEqual([]);
    expect(errs).toEqual([]);
  });
}
