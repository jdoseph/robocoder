import { test, expect } from "@playwright/test";
import { spawn } from "node:child_process";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

// "Export to LeRobot" on #/details/run/<id>, against the real endpoint (tests/support/export_serve.py).
const python = process.env.ROBOCODER_PYTHON || "python3";
let proc;
let origin;

test.beforeAll(async () => {
  proc = spawn(python, [resolve(import.meta.dirname, "support", "export_serve.py")], { stdio: ["ignore", "pipe", "pipe"] });
  origin = await new Promise((ok, fail) => {
    let out = "";
    const timer = setTimeout(() => fail(new Error("serve did not start: " + out)), 30000);
    proc.on("exit", (c) => fail(new Error("serve exited " + c + ": " + out)));
    for (const s of [proc.stdout, proc.stderr]) s.on("data", (d) => {
      out += d;
      const m = out.match(/http:\/\/127\.0\.0\.1:(\d+)/);
      if (m) { clearTimeout(timer); ok(m[0]); }
    });
  });
});
test.afterAll(() => proc?.kill("SIGINT")); // SIGINT so the temp root is removed

const open = async (page, id = "reach001") => {
  await page.goto(`${origin}/web/index.html#/details/run/${id}`);
  await expect(page.locator(".attempts button")).toHaveCount(1);
};
const button = (page) => page.getByRole("button", { name: "Export to LeRobot" });
const status = (page) => page.locator("#export-lerobot-status");

for (const vp of [{ width: 1440, height: 900 }, { width: 390, height: 844 }]) {
  test(`keyboard export downloads the dataset zip (${vp.width}px)`, async ({ page }) => {
    const problems = [];
    page.on("console", (m) => { if (m.type() === "error") problems.push(m.text()); });
    page.on("pageerror", (e) => problems.push(String(e)));
    await page.setViewportSize(vp);
    await open(page);
    const btn = button(page);
    for (let i = 0; i < 30 && !(await btn.evaluate((n) => n === document.activeElement)); i++) await page.keyboard.press("Tab");
    await expect(btn).toBeFocused();
    await expect(btn).toHaveAccessibleDescription(/last attempt/);
    const box = await btn.boundingBox();
    expect(box.height).toBeGreaterThanOrEqual(24);
    expect(box.x + box.width).toBeLessThanOrEqual(vp.width);
    const download = page.waitForEvent("download");
    await page.keyboard.press("Enter");
    const file = await download;
    expect(file.suggestedFilename()).toBe("so101_reach_reach001_lerobot.zip");
    const bytes = readFileSync(await file.path());
    expect(bytes.subarray(0, 2).toString()).toBe("PK");
    expect(bytes.includes("so101_reach_reach001_lerobot/meta/info.json")).toBe(true);
    await expect(status(page)).toHaveAttribute("role", "status");
    await expect(status(page)).toContainText("Downloaded so101_reach_reach001_lerobot.zip");
    await expect(btn).toBeFocused();
    expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
    expect(problems).toEqual([]);
  });
}

test("shows progress, ignores a second press while busy, and shows the server's reason on failure", async ({ page }) => {
  await open(page);
  let calls = 0;
  let release;
  const gate = new Promise((ok) => { release = ok; });
  await page.route("**/api/export/lerobot", async (r) => {
    calls++;
    expect(r.request().postDataJSON()).toEqual({ run_id: "reach001" });
    await gate;
    await r.fulfill({ status: 400, contentType: "application/json", body: JSON.stringify({ error: "<b>no frames</b> to export" }) });
  });
  await button(page).click();
  await expect(status(page)).toContainText("Exporting");
  await expect(button(page)).toHaveAttribute("aria-disabled", "true");
  await button(page).press("Enter");
  release();
  await expect(status(page)).toContainText("Export failed: <b>no frames</b> to export");
  await expect(status(page)).toHaveAttribute("data-kind", "error");
  await expect(button(page)).not.toHaveAttribute("aria-disabled", "true");
  expect(calls).toBe(1);
});

test("runs of other tasks have no export button", async ({ page }) => {
  await open(page, "arm00001");
  await page.waitForLoadState("networkidle");
  await expect(button(page)).toHaveCount(0);
});

test("a static server says the export needs robocoder serve", async ({ page }) => {
  await page.route("**/results/index.json", async (r) => r.fulfill({ body: await (await fetch(`${origin}/results/index.json`)).text(), contentType: "application/json" }));
  await page.goto("/web/index.html#/details/run/reach001");
  await button(page).click();
  await expect(status(page)).toContainText("needs robocoder serve");
});

test("a non-loopback server gets a plain reason, not just \"forbidden\"", async ({ page }) => {
  await page.route("**/api/session", async (r) => {
    const res = await r.fetch();
    const sess = await res.json();
    await r.fulfill({ response: res, json: { ...sess, capabilities: { ...sess.capabilities, loopback: false } } });
  });
  await page.route("**/api/export/lerobot", (r) => r.fulfill({ status: 403, json: { error: "forbidden" } }));
  await open(page);
  await button(page).click();
  await expect(status(page)).toContainText("Export failed: not available with --allow-non-loopback");
});
