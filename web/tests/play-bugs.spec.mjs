import { test, expect } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const FIXTURE = JSON.parse(fs.readFileSync(path.join(here, "../fixtures/index.json"), "utf8"));
const DATA = "/web/fixtures/index.json";
const URL = "/web/index.html?data=" + encodeURIComponent(DATA);

function watchErrors(page) {
  const errs = [];
  page.on("pageerror", (e) => errs.push(`pageerror: ${e.message}`));
  return errs;
}

async function serve(page, runs) {
  await page.route("**/web/fixtures/index.json", (route) => route.fulfill({ json: runs }));
}

test("#63 switching template after opening a run shows no false 'No saved run' error", async ({ page }) => {
  await page.goto(URL + "#/play/fixture-claude-cartpole/1");
  await expect(page.locator("#play-attempts")).toBeVisible();
  await page.locator('#templates li[data-task="arm_reach"] button').click();
  await expect(page.locator("#pane-replay")).not.toContainText("No saved run");
  await expect(page.locator("#pane-replay")).toContainText("saved run");
});

for (const bad of ["#/play/x/notanumber", "#/play/a/b/c", "#/play//1"]) {
  test(`#64 malformed hash ${bad} shows a readable error, not Loading…`, async ({ page }) => {
    await page.goto(URL + bad + "#/details");
    await expect(page.locator("#app")).toContainText(/invalid|malformed/i);
    await expect(page.locator("#app")).not.toContainText("Loading");
  });
}

test("#65 malformed attempt value does not throw on arrow keys", async ({ page }) => {
  const errs = watchErrors(page);
  const runs = JSON.parse(JSON.stringify(FIXTURE));
  const run = runs.find((r) => r.run_id === "fixture-claude-cartpole");
  run.attempts[0].attempt = '2"]';
  await serve(page, runs);
  await page.goto(URL + "#/play/fixture-claude-cartpole");
  const btns = page.locator("#play-attempts button");
  await expect(btns).toHaveCount(run.attempts.length);
  await btns.nth(0).focus();
  await page.keyboard.press("ArrowRight");
  await expect(btns.nth(1)).toHaveAttribute("aria-pressed", "true");
  await expect(btns.nth(1)).toBeFocused();
  await page.keyboard.press("ArrowLeft");
  await expect(btns.nth(0)).toBeFocused();
  expect(errs).toEqual([]);
});

test("#66 selecting a 0-attempt run does not append a nonexistent attempt number", async ({ page }) => {
  const runs = JSON.parse(JSON.stringify(FIXTURE));
  runs.push({ run_id: "empty-run", agent: "a", task: "arm_reach", solved: false, attempts_used: 0, total_wall_seconds: 0, attempts: [] });
  await serve(page, runs);
  await page.goto(URL + "#/play");
  await page.locator("#run-select").selectOption("empty-run");
  await expect(page.locator("#pane-replay")).toContainText("No controller attempts");
  expect(await page.evaluate(() => location.hash)).toBe("#/play/empty-run");
});
