import { test, expect } from "@playwright/test";

const url = (hash) => `/web/index.html?data=${encodeURIComponent("/web/fixtures/workbench.json")}#${hash}`;
test.use({ viewport: { width: 1440, height: 900 } });

test("Run screen shows the attempt's plain-English explanation as text", async ({ page }) => {
  await page.goto(url("/run/wb-claude-cartpole?a=1"));
  await expect(page.locator("#result #explanation")).toHaveText("The pole fell over on seeds 3 and 4 because the cart pushed too hard. 1 of 3 seeds passed.");
  await page.goto(url("/run/wb-claude-arm?a=1")); // no explanation saved: no empty paragraph
  await expect(page.locator("#result h2")).toBeVisible();
  await expect(page.locator("#explanation")).toHaveCount(0);
});

test("held-out line shows a seed count, not a percentage", async ({ page }) => {
  await page.goto(url("/run/wb-claude-cartpole?a=2"));
  await expect(page.locator(".heldout-line")).toHaveText("Passed 10 of 10 held-out seeds");
});

test("held-out line without a saved count says only that it passed", async ({ page }) => {
  await page.route("**/fixtures/workbench.json", async (route) => {
    const j = await (await route.fetch()).json();
    for (const a of j[0].attempts) delete a.heldout_total;
    await route.fulfill({ json: j });
  });
  await page.goto(url("/run/wb-claude-cartpole?a=2"));
  await expect(page.locator(".heldout-line")).toHaveText("Passed held-out seeds");
});

test("'All runs' goes to the Leaderboard screen, not the legacy details page", async ({ page }) => {
  await page.goto(url("/run/wb-claude-cartpole"));
  await expect(page.locator("#runlist a.all")).toHaveAttribute("href", "#/leaderboard");
  await page.locator("#runlist a.all").click();
  await expect(page.locator("#lb h1")).toHaveText("Leaderboard");
});

test("a slow /api/session answer does not overwrite the screen the user already moved to", async ({ page }) => {
  let release;
  const gate = new Promise((r) => { release = r; });
  let asked;
  const sessionAsked = new Promise((r) => { asked = r; });
  await page.route("**/api/session", async (route) => { asked(); await gate; await route.fulfill({ json: { csrf: "x", tasks: ["cartpole_balance"], providers: ["anthropic"], active_run_id: null } }); });
  await page.goto(url("/new"));
  await sessionAsked; // the New run screen is now waiting on the session
  await page.evaluate(() => { location.hash = "#/leaderboard"; });
  await expect(page.locator("#lb h1")).toHaveText("Leaderboard");
  release();
  await page.waitForTimeout(300);
  await expect(page.locator("#lb h1")).toHaveText("Leaderboard");
  await expect(page.locator("#newrun")).toHaveCount(0);
});

test("a slow older feedback response cannot overwrite a newer one", async ({ page }) => {
  let n = 0;
  await page.route("**/feedback/wb1_a1.md", async (route) => {
    const mine = ++n;
    if (mine === 1) await new Promise((r) => setTimeout(r, 900));
    await route.fulfill({ contentType: "text/plain", body: mine === 1 ? "OLD feedback" : "NEW feedback" });
  });
  await page.goto(url("/run/wb-claude-cartpole?a=1"));
  await page.locator("#btn-feedback").click();
  await page.locator("#panel-feedback button", { hasText: "Close" }).click();
  await page.locator("#btn-feedback").click();
  await expect(page.locator("#panel-feedback pre")).toHaveText("NEW feedback");
  await page.waitForTimeout(1200);
  await expect(page.locator("#panel-feedback pre")).toHaveText("NEW feedback");
});
