// The acrobot, cart-pole swing-up and gantry pick-and-place models (docs/MASCOT.md, "Scenes") on the run page of an attempt without a clip.
import { test, expect } from "@playwright/test";

test.use({ launchOptions: { args: ["--use-angle=swiftshader", "--enable-unsafe-swiftshader"] }, viewport: { width: 1199, height: 860 } }); // without the 3D foreman, who loads files of his own
test.describe.configure({ timeout: 90_000 });

const ROBOT = "#no-clip .scene3d";
const TASKS = [["acrobot_swingup", "acrobot", "acrobot.glb"], ["cartpole_swingup", "swingup", "swingup.glb"], ["pick_place", "gantry", "gantry.glb"]];

async function open(page, task) {
  const seen = { errors: [], models: [] };
  // the static server has no /api/session
  page.on("console", (m) => { if (m.type() === "error" && !/\/api\/session$/.test(m.location()?.url || "")) seen.errors.push(m.text()); });
  page.on("pageerror", (e) => seen.errors.push(String(e)));
  page.on("request", (r) => { if (r.url().endsWith(".glb")) seen.models.push(r.url().split("/").pop()); });
  await page.route("**/one-run.json", async (r) => {
    const runs = await (await page.request.get("/web/fixtures/workbench.json")).json();
    await r.fulfill({ json: [{ ...runs.find((x) => x.run_id === "wb-agy-cartpole"), task }] });
  });
  await page.goto(`/web/index.html?data=${encodeURIComponent("/web/fixtures/one-run.json")}#/run/wb-agy-cartpole`);
  await expect(page.locator("#no-clip")).toContainText("No video for this attempt");
  return seen;
}

for (const [task, scene, model] of TASKS) {
  test(`${task}: an attempt without a clip shows its moving 3D model`, async ({ page }) => {
    const seen = await open(page, task);
    await expect(page.locator(`${ROBOT} img`)).toHaveAttribute("src", `scenes/${scene}.png`);
    await expect.poll(() => page.locator(`${ROBOT} img`).evaluate((i) => i.naturalWidth)).toBe(600);
    await expect(page.locator(ROBOT)).toHaveAttribute("data-view", "3d", { timeout: 45_000 });
    const canvas = page.locator(`${ROBOT} canvas`);
    await expect(canvas).toBeVisible();
    const first = (await canvas.screenshot()).toString("base64");
    await expect.poll(async () => (await canvas.screenshot()).toString("base64") !== first).toBe(true);
    expect(seen.models).toEqual([model]);
    expect(seen.errors).toEqual([]);
  });

  test(`${task}: reduced motion keeps the picture and downloads no model`, async ({ page }) => {
    await page.emulateMedia({ reducedMotion: "reduce" });
    const seen = await open(page, task);
    await expect(page.locator(`${ROBOT} img`)).toBeVisible();
    await expect.poll(() => page.locator(`${ROBOT} img`).evaluate((i) => i.naturalWidth)).toBe(600);
    await page.waitForTimeout(1500); // longer than the wait before a download
    await expect(page.locator(ROBOT)).toHaveAttribute("data-view", "png");
    expect(seen.models).toEqual([]);
  });
}
