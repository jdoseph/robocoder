import { test, expect } from "@playwright/test";
import { attempt1, liveRun } from "./support/live_run.mjs";

const url = (hash) => `/web/index.html?data=${encodeURIComponent("/web/fixtures/workbench.json")}#${hash}`;
// The Run list button is in the static page; it works once the first render is done, which ends by focusing the heading.
const load = async (page, hash) => {
  await page.goto(url(hash));
  await expect(page.locator("#runcard h1")).toBeFocused();
};
const inertCount = (page) => page.locator("[inert]").count();

// What is painted on top at each point of a grid over the viewport: "drawer", "bar" (the header row with the Run list button) or the stray element.
// inert elements are skipped by elementFromPoint though they are still painted, so inert is lifted while probing.
const strays = (page) => page.evaluate(() => {
  const inert = [...document.querySelectorAll("[inert]")];
  inert.forEach((n) => { n.inert = false; });
  const bar = document.getElementById("drawer-toggle").getBoundingClientRect().bottom;
  const out = new Set();
  for (let y = 1; y < innerHeight; y += 4) for (let x = 1; x < innerWidth; x += 4) {
    const n = document.elementFromPoint(x, y);
    if (n?.closest("#runlist")) continue;
    if (y <= bar + 8 && (n?.id === "top" || n?.closest("#drawer-toggle, .brand"))) continue;
    out.add(`${n?.tagName}#${n?.id || n?.parentElement?.id} "${(n?.textContent || "").trim().slice(0, 20)}"`);
  }
  inert.forEach((n) => { n.inert = true; });
  return [...out];
});

for (const width of [390, 320]) {
  for (const hash of ["/", "/run/wb-claude-cartpole?a=1"]) {
    test(`${width}px ${hash}: nothing from the page behind shows beside the open Runs drawer`, async ({ page }) => {
      await page.setViewportSize({ width, height: 844 });
      await load(page, hash);
      await page.evaluate(() => scrollTo(0, 40)); // the button is still in reach, the header is not at the top
      await page.locator("#drawer-toggle").click();
      await expect(page.locator("#runlist")).toBeVisible();
      expect(await strays(page)).toEqual([]);
      await page.mouse.move(width / 2, 600);
      await page.mouse.wheel(0, 400);
      await page.waitForTimeout(200);
      expect(await strays(page), "after a scroll").toEqual([]);
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    });
  }
}

test("390px: the page behind the open drawer is inert, focus stays in the drawer, Escape closes it", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await load(page, "/run/wb-claude-cartpole?a=1");
  const toggle = page.locator("#drawer-toggle");
  await toggle.focus();
  await page.keyboard.press("Enter");
  await expect(toggle).toHaveAttribute("aria-expanded", "true");
  for (const s of ["#runcard", "#sim", "#top nav", "#new-run"]) await expect(page.locator(s), s).toHaveJSProperty("inert", true);
  let inDrawer = 0;
  for (let i = 0; i < 14; i++) {
    await page.keyboard.press("Tab");
    const at = await page.evaluate(() => { const n = document.activeElement; return n.closest("#runlist") ? "drawer" : n.id || n.tagName; });
    expect(["drawer", "drawer-toggle"]).toContain(at);
    if (at === "drawer") inDrawer += 1;
  }
  expect(inDrawer).toBeGreaterThan(4);
  await toggle.focus();
  await page.keyboard.press("Shift+Tab");
  await expect(page.locator("#runlist a.all")).toBeFocused();
  await page.locator("#runlist a").first().focus();
  await page.keyboard.press("ArrowRight"); // moves between attempts of the run behind when the drawer is closed
  await expect(page).toHaveURL(/a=1$/);
  await page.keyboard.press("Escape");
  await expect(page.locator("#runlist")).toBeHidden();
  await expect(toggle).toHaveAttribute("aria-expanded", "false");
  await expect(toggle).toBeFocused();
  expect(await inertCount(page)).toBe(0);
  await page.keyboard.press("ArrowRight");
  await expect(page).toHaveURL(/a=2$/);
});

test("390px: opening the drawer takes focus off the page behind (Safari does not focus a clicked button)", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await load(page, "/run/wb-claude-cartpole?a=1");
  await page.locator("#strip a").first().focus();
  await page.locator("#drawer-toggle").evaluate((b) => b.click());
  await expect(page.locator("#drawer-toggle")).toBeFocused();
});

test("390px: choosing a run closes the drawer and frees the page", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await load(page, "/");
  await page.locator("#drawer-toggle").click();
  await page.locator("#runlist li a").nth(1).click();
  await expect(page.locator("#runlist")).toBeHidden();
  await expect(page.locator("#runcard h1")).toBeFocused();
  expect(await inertCount(page)).toBe(0);
  await page.mouse.move(195, 600);
  await page.mouse.wheel(0, 300);
  await expect.poll(() => page.evaluate(() => scrollY)).toBeGreaterThan(0);
});

test("768px: the drawer keeps its place and the page beside it stays usable; turning the phone updates it", async ({ page }) => {
  await page.setViewportSize({ width: 768, height: 1024 });
  await load(page, "/run/wb-claude-cartpole?a=1");
  await page.locator("#drawer-toggle").click();
  expect(await page.locator("#runlist").boundingBox()).toEqual({ x: 12, y: 64, width: 280, height: 948 });
  expect(await inertCount(page)).toBe(0);
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(page.locator("#runcard")).toHaveJSProperty("inert", true);
  await page.setViewportSize({ width: 1280, height: 800 });
  await expect.poll(() => inertCount(page)).toBe(0);
  expect((await page.locator("#runlist").boundingBox()).width).toBe(248);
});

// #148: an attempt of the live run that starts or ends redraws the page.
for (const width of [390, 768]) {
  for (const hash of ["/", "/run/live"]) {
    test(`${width}px ${hash}: the open drawer stays open and keeps the focus and its place while the live run updates`, async ({ page }) => {
      const errs = [];
      page.on("pageerror", (e) => errs.push(String(e)));
      await page.emulateMedia({ reducedMotion: "reduce" });
      await page.setViewportSize({ width, height: 700 });
      await liveRun(page);
      await page.goto(url(hash));
      await expect.poll(() => page.evaluate(() => Boolean(window.stream))).toBe(true);
      await attempt1(page);
      await expect(page.locator("#result h2")).toHaveText("Attempt 1 is running");
      const toggle = page.locator("#drawer-toggle"), rows = page.locator("#runlist ul");
      await toggle.click();
      const send = (type, d) => page.evaluate(([t, x]) => window.stream.on[t]({ data: JSON.stringify({ type: t, ...x }) }), [type, d]);
      const stays = async (focused, text) => {
        await expect(page.locator("#result h2")).toHaveText(text);
        await expect(page.locator("#runlist")).toBeVisible();
        await expect(toggle).toHaveAttribute("aria-expanded", "true");
        await expect(focused).toBeFocused();
        expect(await rows.evaluate((n) => n.scrollTop)).toBe(40);
        for (const s of ["#runcard", "#sim", "#top nav"]) await expect(page.locator(s), s).toHaveJSProperty("inert", width === 390);
      };
      await page.addStyleTag({ content: "#runlist ul { max-height:120px }" }); // so that it scrolls with any number of runs
      const all = page.locator("#runlist a.all");
      await all.focus();
      await rows.evaluate((n) => { n.scrollTop = 40; });
      await send("attempt_finished", { attempt: 1, passed: false });
      await stays(all, /^Attempt 1 (?!is running)/);
      const row = page.locator("#runlist li a").nth(1);
      await row.focus();
      await rows.evaluate((n) => { n.scrollTop = 40; });
      await send("attempt_started", { attempt: 2 });
      await stays(row, "Attempt 2 is running");
      await toggle.focus();
      await send("attempt_finished", { attempt: 2, passed: false });
      await stays(toggle, /^Attempt 2 (?!is running)/);
      await toggle.click();
      await expect(page.locator("#runlist")).toBeHidden();
      expect(await inertCount(page)).toBe(0);
      await send("attempt_started", { attempt: 3 });
      await expect(page.locator("#result h2")).toHaveText("Attempt 3 is running");
      await expect(page.locator("#runlist")).toBeHidden(); // closed stays closed
      expect(errs).toEqual([]);
    });
  }
}

// #149: the browser gives no click to a link that was replaced between press and release.
test("a run pressed while the live run updates still opens, and the update shows after the release", async ({ page }) => {
  await liveRun(page);
  await page.goto(url("/run/live"));
  await expect.poll(() => page.evaluate(() => Boolean(window.stream))).toBe(true);
  await attempt1(page);
  const h2 = page.locator("#result h2"), row = page.locator("#runlist li a").nth(1);
  // comes back once the page has had the time to redraw, which it must not do while the button is down
  const send = (type, d) => page.evaluate(([t, x]) => {
    window.stream.on[t]({ data: JSON.stringify({ type: t, ...x }) });
    return new Promise((ok) => setTimeout(ok, 300));
  }, [type, d]);
  await expect(h2).toHaveText("Attempt 1 is running");
  const href = await row.getAttribute("href");
  await row.hover();
  await page.mouse.down();
  await send("attempt_finished", { attempt: 1, passed: false });
  await page.mouse.up();
  await expect(page).toHaveURL((u) => u.hash === href);
  await page.goBack();
  await expect(h2).toHaveText(/^Attempt 1 (?!is running)/);
  for (const [n, letGo] of [[2, () => page.mouse.up()], [3, () => page.evaluate(() => window.dispatchEvent(new Event("blur")))]]) { // blur: released in another window
    const before = await h2.textContent();
    await page.locator("#home-foreman + ul a").first().hover();
    await page.mouse.down();
    await send("attempt_started", { attempt: n });
    expect(await h2.textContent()).toBe(before);
    await letGo();
    await expect(h2).toHaveText(`Attempt ${n} is running`);
    await page.mouse.up();
  }
  await page.locator("#runcard h1").hover(); // not a link or button: nothing to wait for
  await page.mouse.down();
  await send("attempt_started", { attempt: 4 });
  await expect(h2).toHaveText("Attempt 4 is running");
  await page.mouse.up();
});

// #145: these pages have no run list, so a button for it would do nothing.
for (const width of [1199, 701, 390, 320]) {
  test(`${width}px: the Run list button is only on pages with a run list`, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    const toggle = page.locator("#drawer-toggle");
    await load(page, "/");
    await expect(toggle).toBeVisible();
    for (const hash of ["/leaderboard", "/jobs", "/tasks", "/new", "/tasks/new", "/run/no-such-run"]) {
      await page.evaluate((h) => { location.hash = h; }, hash);
      await expect(page.locator("#runlist"), hash).toHaveCount(0);
      await expect(page.locator("#app h1"), hash).toBeFocused();
      await expect(toggle, hash).toBeHidden();
      expect(await page.evaluate(() => document.documentElement.scrollWidth), hash).toBeLessThanOrEqual(width);
    }
    await page.locator("#nav-runs").click();
    await expect(page.locator("#runcard h1")).toBeFocused();
    await toggle.click();
    await expect(page.locator("#runlist")).toBeVisible();
    await expect(toggle).toHaveAttribute("aria-expanded", "true");
  });
}

test("390px: leaving for a page without a run list while the Run list button has the focus moves it to the heading", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await load(page, "/");
  await page.evaluate(() => { location.hash = "/leaderboard"; });
  await expect(page.locator("#lb h1")).toBeFocused();
  await page.goBack();
  await expect(page.locator("#runcard h1")).toBeFocused();
  await page.locator("#drawer-toggle").click();
  await expect(page.locator("#drawer-toggle")).toBeFocused();
  await page.goForward();
  await expect(page.locator("#lb h1")).toBeFocused();
  await expect(page.locator("#drawer-toggle")).toBeHidden();
  expect(await inertCount(page)).toBe(0);
});
