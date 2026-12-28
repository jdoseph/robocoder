import { test, expect } from "@playwright/test";
import { spawn, spawnSync } from "node:child_process";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

const url = (hash) => `/web/index.html?data=${encodeURIComponent("/web/fixtures/workbench.json")}#${hash}`;
const SHOTS = process.env.SHOTS_DIR;

function watch(page) {
  const errs = [];
  page.on("console", (m) => { if (m.type() === "error") errs.push(m.text()); });
  page.on("pageerror", (e) => errs.push(String(e)));
  return errs;
}
const noScroll = async (page) => {
  const o = await page.evaluate(() => ({ h: document.documentElement.scrollHeight, w: document.documentElement.scrollWidth, ih: innerHeight, iw: innerWidth }));
  expect(o.h).toBeLessThanOrEqual(o.ih);
  expect(o.w).toBeLessThanOrEqual(o.iw);
};

test("arrow keys do not leak from the Run screen into another page", async ({ page }) => {
  await page.goto(url("/run/wb-claude-cartpole?a=1"));
  await page.locator("#strip a[aria-current=step]").waitFor();
  await page.goto(url("/tasks"));
  await page.waitForSelector('[data-route="tasks"]');
  await page.keyboard.press("ArrowRight");
  await expect(page).toHaveURL(/#\/tasks$/);
});

test.describe("1440x900", () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  test("Run screen: layout, tiles, failure callout, no scroll, no console errors", async ({ page }) => {
    const errs = watch(page);
    await page.goto(url("/run/wb-claude-arm"));
    await expect(page.locator("#runcard h1")).toHaveText("arm_reach");
    await expect(page.locator("#runlist")).toBeVisible();
    expect((await page.locator("#runlist").boundingBox()).width).toBeCloseTo(248, 0);
    expect((await page.locator("#runcard").boundingBox()).width).toBeCloseTo(440, 0);
    await expect(page.locator("#runlist a[aria-current=true]")).toHaveCount(1);
    await expect(page.locator("nav[aria-label=Main] a[aria-current=page]")).toHaveText("Runs");
    await expect(page.locator("#strip li")).toHaveCount(3);
    await expect(page.locator("#strip a[aria-current=step]")).toHaveAttribute("aria-label", /Attempt 3, failed, showing/);
    await expect(page.locator("#result h2")).toContainText(/^Attempt 3 /);
    await expect(page.locator("#result .callout strong")).toContainText(/failed/);
    await expect(page.locator("#result .summary")).toContainText(/^\+\d+ -\d+ in controller\.py$/);
    await expect(page.locator("#live")).toHaveCount(0);
    await expect(page.locator("#sim")).toBeVisible();
    await expect(page.locator("#playbtn")).toBeVisible();
    await noScroll(page);
    // fonts are self-hosted
    expect(await page.evaluate(() => getComputedStyle(document.body).fontFamily)).toContain("Atkinson Hyperlegible Next");
    expect(await page.evaluate(() => document.fonts.check("400 15px 'Atkinson Hyperlegible Next'"))).toBe(true);
    if (SHOTS) await page.screenshot({ path: `${SHOTS}/run-1440x900.png` });
    expect(errs).toEqual([]);
  });

  test("Run screen: arrows move between attempts, URL holds state, feedback and code panels", async ({ page }) => {
    const errs = watch(page);
    await page.goto(url("/run/wb-claude-cartpole"));
    await page.locator("#strip a[aria-current=step]").waitFor();
    await page.keyboard.press("ArrowLeft");
    await expect(page).toHaveURL(/a=1/);
    await expect(page.locator("#strip a[aria-current=step]")).toHaveAttribute("aria-label", /Attempt 1/);
    await page.keyboard.press("ArrowRight");
    await expect(page).toHaveURL(/a=2/);
    await page.locator("#btn-code").click();
    await expect(page.locator("#panel-code")).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(page.locator("#panel-code")).toBeHidden();
    await page.goto(url("/run/wb-claude-cartpole?a=1"));
    await expect(page.locator("#btn-feedback")).toBeVisible();
    await page.locator("#btn-feedback").click();
    await expect(page.locator("#panel-feedback pre")).not.toBeEmpty();
    await expect(page.locator("#panel-feedback")).toBeVisible();
    await noScroll(page);
    expect(errs).toEqual([]);
  });

  test("Run screen: a saved run without a clip blames nothing; empty results show No runs yet", async ({ page }) => {
    const errs = watch(page);
    await page.goto(url("/run/wb-claude-arm"));
    await expect(page.locator("#no-clip")).toContainText("No video for this attempt. None was saved with this run.");
    await expect(page.locator("#no-clip")).not.toContainText("EGL");
    await page.goto(`/web/index.html?data=${encodeURIComponent("/web/fixtures/empty.json")}#/`);
    await expect(page.locator("#no-runs")).toContainText("No runs yet.");
    await expect(page.locator("#no-runs a")).toHaveText("New run");
    await noScroll(page);
    expect(errs.filter((e) => !/404|empty\.json|Failed to load resource/.test(e))).toEqual([]);
  });

  test("Leaderboard: gate band, agents table, by-task grid, side panel, no scroll, no console errors", async ({ page }) => {
    const errs = watch(page);
    await page.goto(url("/leaderboard"));
    await expect(page.locator("#lb h1")).toHaveText("Leaderboard");
    await expect(page.locator("nav[aria-label=Main] a[aria-current=page]")).toHaveText("Leaderboard");
    await expect(page.locator("#gate h2")).toHaveText("Not ranked yet");
    await expect(page.locator("#gate .meter")).toHaveAttribute("aria-label", /^\d of 6 checks passing$/);
    await expect(page.locator("#gate .meter i")).toHaveCount(6);
    if (SHOTS) await page.screenshot({ path: `${SHOTS}/leaderboard-1440x900.png` });
    await page.locator("#gate summary").click();
    await expect(page.locator("#gate li")).toHaveCount(6);
    await expect(page.locator("#agents tbody tr")).toHaveCount(2);
    await expect(page.locator("#agents th")).toHaveText(["Agent", "Solved", "Pass rate", "Avg attempts", "Median time", "Cost per solve", "Held-out"]);
    await expect(page.locator("#agents tr[aria-selected=true]")).toHaveCount(1);
    await expect(page.locator("#agentpanel")).toBeVisible();
    expect((await page.locator("#agentpanel").boundingBox()).width).toBeCloseTo(340, 0);
    await expect(page.locator("#agentpanel .btn.primary")).toHaveText(/^Run \w+ on more tasks$/);
    await expect(page.locator("#bytask a").first()).toHaveAttribute("aria-label", /: (solved in|failed after)/);
    await noScroll(page);
    // select the other agent: URL holds it, panel follows
    await page.locator("#agents tbody tr").nth(1).click();
    await expect(page).toHaveURL(/agent=/);
    await expect(page.locator("#agents tr[aria-selected=true]")).toHaveCount(1);
    // by-task link goes to the Run screen
    await page.locator("#bytask a").first().click();
    await expect(page).toHaveURL(/#\/run\//);
    await expect(page.locator("#runcard")).toBeVisible();
    expect(errs).toEqual([]);
  });

  test("New run without a server links to the saved runs", async ({ page }) => {
    await page.goto(url("/new?agent=claude"));
    await expect(page.locator("#newrun-static")).toContainText("robocoder serve");
    await page.locator("#to-runs").click();
    await expect(page.locator("#runcard")).toBeVisible();
  });

  test("keyboard focus ring is 3px ink", async ({ page }) => {
    await page.goto(url("/leaderboard"));
    await page.keyboard.press("Tab");
    const o = await page.evaluate(() => { const s = getComputedStyle(document.activeElement); return [s.outlineWidth, s.outlineOffset]; });
    expect(o).toEqual(["3px", "2px"]);
  });
});

test("1100px: run list is a drawer, leaderboard panel drops below, no sideways scroll", async ({ page }) => {
  const errs = watch(page);
  await page.setViewportSize({ width: 1100, height: 900 });
  await page.goto(url("/run/wb-claude-arm"));
  await expect(page.locator("#runlist")).toBeHidden();
  await page.locator("#drawer-toggle").click();
  await expect(page.locator("#runlist")).toBeVisible();
  await expect(page.locator("#drawer-toggle")).toHaveAttribute("aria-expanded", "true");
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.goto(url("/leaderboard"));
  const lb = await page.locator("#lb").boundingBox();
  const side = await page.locator("#agentpanel").boundingBox();
  expect(side.y).toBeGreaterThanOrEqual(lb.y + lb.height - 1);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  expect(errs).toEqual([]);
});

// Browser runs under the real `robocoder serve` draw a clip, or say why there is none (#138).
async function serve(env = {}) {
  const repo = resolve(import.meta.dirname, "..", "..");
  const proc = spawn(process.env.ROBOCODER_PYTHON || "python3", ["-m", "robocoder.cli", "serve", "--port", "0"],
    { cwd: repo, env: { ...process.env, PYTHONPATH: repo, ...env }, stdio: ["ignore", "pipe", "pipe"] });
  const origin = await new Promise((ok, fail) => {
    let out = "";
    const timer = setTimeout(() => { proc.kill(); fail(new Error("serve did not start: " + out)); }, 30000);
    proc.on("exit", (c) => { clearTimeout(timer); fail(new Error(`serve exited ${c}: ${out}`)); });
    for (const s of [proc.stdout, proc.stderr]) s.on("data", (d) => { out += d; const m = out.match(/http:\/\/127\.0\.0\.1:\d+/); if (m) { clearTimeout(timer); ok(m[0]); } });
  });
  return { proc, origin };
}
async function runDemo(page, origin) {
  await page.goto(`${origin}/web/index.html?data=${encodeURIComponent("/web/fixtures/empty.json")}#/start`);
  await page.getByRole("button", { name: "Try a demo" }).click();
  await expect(page.locator("#runcard .line")).toContainText("ran out of attempts", { timeout: 60000 });
}

test("a demo run shows its video, also after a reload", async ({ page }) => {
  test.skip(spawnSync("ffmpeg", ["-version"]).status !== 0, "needs ffmpeg; the next test covers a computer without it");
  test.setTimeout(90000);
  const { proc, origin } = await serve();
  try {
    const errs = watch(page);
    await runDemo(page, origin);
    const video = page.locator("#stage video");
    for (const when of ["when the run ends", "after a reload"]) {
      await expect.poll(() => video.evaluate((v) => v.readyState), { message: when, timeout: 15000 }).toBeGreaterThanOrEqual(2);
      expect(await video.evaluate((v) => [v.videoWidth, v.videoHeight, v.duration > 0.5]), when).toEqual([320, 240, true]);
      await expect(page.locator("#stage .chip")).toHaveText("Clip shows seed 0");
      await expect(page.locator("#no-clip")).toHaveCount(0);
      if (when === "when the run ends") await page.reload();
    }
    await page.locator("#scrub").fill("800");
    await expect.poll(() => video.evaluate((v) => v.currentTime / v.duration), { message: "the time slider works" }).toBeGreaterThan(0.75);
    await page.locator("#scrub").fill("0");
    await page.locator("#playbtn").click();
    await expect.poll(() => video.evaluate((v) => v.currentTime), { message: "it plays" }).toBeGreaterThan(0.2);
    if (SHOTS) await page.screenshot({ path: `${SHOTS}/demo-clip.png` });
    expect(errs).toEqual([]);
  } finally { proc.kill(); }
});

for (const reducedMotion of ["no-preference", "reduce"]) {
  test(`without a working ffmpeg a demo run shows the moving picture and the reason (motion: ${reducedMotion})`, async ({ page }) => {
    test.setTimeout(90000);
    await page.emulateMedia({ reducedMotion });
    const bin = mkdtempSync(join(tmpdir(), "no-ffmpeg-"));
    writeFileSync(join(bin, "ffmpeg"), "#!/bin/sh\nexit 1\n", { mode: 0o755 });
    const { proc, origin } = await serve({ PATH: `${bin}:${process.env.PATH}` });
    try {
      const errs = watch(page);
      await runDemo(page, origin);
      const picture = page.locator("#stage img.clip"), play = page.locator("#playbtn");
      if (reducedMotion === "reduce") {
        await expect(picture, "nothing moves before Play").toBeHidden();
        await play.click();
      }
      await expect(picture).toBeVisible();
      expect(await picture.evaluate(async (i) => { await i.decode(); return [i.naturalWidth, i.naturalHeight]; })).toEqual([320, 240]);
      await expect(page.locator("#stage")).toContainText("The video file could not be made");
      await expect(page.locator("#stage .chip")).toHaveText("Clip shows seed 0");
      await expect(page.locator("#scrub")).toBeDisabled();
      await expect(play).toHaveAccessibleName("Pause");
      if (SHOTS) await page.screenshot({ path: `${SHOTS}/gif.png` });
      await play.click();
      await expect(picture).toBeHidden();
      expect(errs).toEqual([]);
    } finally { proc.kill(); rmSync(bin, { recursive: true }); }
  });
}

test("without a graphics driver a demo run says so, and what to do", async ({ page }) => {
  test.skip(process.platform !== "linux", "takes the EGL driver away, for the server process only");
  test.setTimeout(90000);
  const { proc, origin } = await serve({ MUJOCO_GL: "egl", __EGL_VENDOR_LIBRARY_FILENAMES: "/nonexistent.json" });
  try {
    await runDemo(page, origin);
    const box = page.locator("#no-clip");
    await expect(box).toContainText("No video for this attempt.");
    await expect(box).toContainText("no working graphics driver");
    await expect(box).toContainText("sudo apt install libegl1 libegl-mesa0");
    await box.getByText("Details").click();
    const detail = box.locator("details code");
    await expect(detail).toContainText("Cannot initialize a EGL device display");
    const [inner, outer] = [await detail.boundingBox(), await box.boundingBox()];
    expect(inner.x + inner.width, "the detail wraps").toBeLessThanOrEqual(outer.x + outer.width);
    if (SHOTS) await page.screenshot({ path: `${SHOTS}/no-driver.png` });
  } finally { proc.kill(); }
});
