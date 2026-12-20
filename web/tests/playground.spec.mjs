import { test, expect } from "@playwright/test";

const DATA = "/web/fixtures/index.json";
const URL = "/web/index.html?data=" + encodeURIComponent(DATA);
const TASKS = ["acrobot_swingup", "arm_reach", "biped_balance", "block_push", "block_push_wall", "cartpole_balance", "cartpole_swingup", "pick_place", "so101_pick_place", "so101_reach", "so101_stack"];

function watchErrors(page) {
  const errs = [];
  page.on("pageerror", (e) => errs.push(`pageerror: ${e.message}`));
  page.on("console", (m) => { if (m.type() === "error") errs.push(`console: ${m.text()}`); });
  return errs;
}

test("#/play loads the read-only shell with its three panes and the read-only label", async ({ page }) => {
  const errs = watchErrors(page);
  await page.goto(URL + "#/play");
  await expect(page.locator("#play")).toBeVisible();
  await expect(page.locator("#play-banner")).toContainText("Read-only preview");
  await expect(page.locator("#play-banner")).toContainText("running agents from the browser comes in a later slice");
  for (const id of ["#pane-goal", "#pane-replay", "#pane-code"]) await expect(page.locator(id)).toBeVisible();
  expect(errs).toEqual([]);
});

test("templates list every task with a one-line goal", async ({ page }) => {
  await page.goto(URL + "#/play");
  const items = page.locator("#templates li");
  await expect(items).toHaveCount(TASKS.length);
  for (const t of TASKS) {
    const item = page.locator(`#templates li[data-task="${t}"]`);
    await expect(item).toContainText(t);
    await expect(item.locator(".goal")).not.toHaveText("");
  }
  await expect(page.locator('#templates li[data-task="cartpole_balance"] .goal')).toHaveText("Balance a pole upright on a moving cart for 10 s.");
});

test("choosing a template narrows the run picker; picking a run + attempt shows clip, failure and diff", async ({ page }) => {
  const errs = watchErrors(page);
  await page.goto(URL + "#/play");
  await page.locator('#templates li[data-task="cartpole_balance"] button').click();
  const options = page.locator("#run-select option:not([value=''])");
  await expect(options).toHaveCount(1);
  await page.locator("#run-select").selectOption("fixture-claude-cartpole");
  await expect(page.locator("#pane-replay video")).toHaveAttribute("src", /clips\/cartpole_1\.mp4$/);
  await expect(page.locator("#failure")).toContainText("pole_fell");
  await expect(page.locator("#diff")).toContainText("No previous attempt");
  await expect(page.locator("#pane-code #code")).toContainText("def control");
  expect(errs).toEqual([]);
});

test("attempt switching updates clip, failure and diff; arrow keys move between attempts", async ({ page }) => {
  await page.goto(URL + "#/play/fixture-claude-cartpole/1");
  const a1 = page.locator('#play-attempts button[data-attempt="1"]');
  const a2 = page.locator('#play-attempts button[data-attempt="2"]');
  await expect(a1).toHaveAttribute("aria-pressed", "true");
  await a2.click();
  await expect(a2).toHaveAttribute("aria-pressed", "true");
  await expect(page.locator("#pane-replay video")).toHaveAttribute("src", /clips\/cartpole_2\.mp4$/);
  await expect(page.locator("#pane-code h3").first()).toHaveText("Passed");
  await expect(page.locator("#failure")).toContainText("pole stayed");
  await expect(page.locator("#diff .add").first()).toBeVisible();
  await expect(page.locator("#diff .del").first()).toBeVisible();
  await a2.focus();
  await page.keyboard.press("ArrowLeft");
  await expect(a1).toHaveAttribute("aria-pressed", "true");
  await expect(a1).toBeFocused();
  await page.keyboard.press("ArrowRight");
  await expect(a2).toHaveAttribute("aria-pressed", "true");
});

test("a template with no saved runs says so; back-link returns to the leaderboard, which links to #/play", async ({ page }) => {
  await page.goto(URL + "#/play");
  await page.locator('#templates li[data-task="block_push"] button').click();
  await expect(page.locator("#pane-replay")).toContainText("No saved runs for block_push");
  await page.locator("#play-back").click();
  await expect(page).toHaveURL(/#\/leaderboard$/);
  await expect(page.locator("#lb")).toBeVisible();
  await page.locator("#play-link").click();
  await expect(page).toHaveURL(/#\/play$/);
  await expect(page.locator("#play")).toBeVisible();
});

test("unknown run id degrades to a message, not an error", async ({ page }) => {
  const errs = watchErrors(page);
  await page.goto(URL + "#/play/nope/9");
  await expect(page.locator("#play")).toBeVisible();
  await expect(page.locator("#pane-replay")).toContainText("No saved run");
  expect(errs).toEqual([]);
});

test("390 px: panes stack and the page does not scroll sideways", async ({ page }) => {
  const errs = watchErrors(page);
  await page.setViewportSize({ width: 390, height: 800 });
  await page.goto(URL + "#/play/fixture-claude-cartpole/2");
  await expect(page.locator("#pane-code #diff")).toBeVisible();
  const boxes = await Promise.all(["#pane-goal", "#pane-replay", "#pane-code"].map((s) => page.locator(s).boundingBox()));
  expect(boxes[0].y + boxes[0].height).toBeLessThanOrEqual(boxes[1].y + 1);
  expect(boxes[1].y + boxes[1].height).toBeLessThanOrEqual(boxes[2].y + 1);
  const over = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(over).toBeLessThanOrEqual(0);
  expect(errs).toEqual([]);
});

test("real results index also loads on #/play without errors", async ({ page }) => {
  const errs = watchErrors(page);
  await page.goto("/web/index.html#/play");
  await expect(page.locator("#templates li")).toHaveCount(TASKS.length);
  expect(errs).toEqual([]);
});
