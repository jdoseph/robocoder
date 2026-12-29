// "Model output": what the model answered in an attempt, why it stopped and what code was taken from it, in a modal.
import { test, expect } from "@playwright/test";
import { spawn } from "node:child_process";
import { resolve } from "node:path";

const python = process.env.ROBOCODER_PYTHON || "python3";
const helper = resolve(import.meta.dirname, "support", "scripted_serve.py");
const KEY = "sk-ant-test-0123456789abcdefghij";
const shots = process.env.SHOT_DIR; // set by hand to keep screenshots
const noSideScroll = async (page) => expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);

async function start(mode) {
  const proc = spawn(python, [helper, mode], { env: { ...process.env, PYTHONPATH: resolve(import.meta.dirname, "..", "..") }, stdio: ["ignore", "pipe", "pipe"] });
  const origin = await new Promise((ok, fail) => {
    let out = "";
    const timer = setTimeout(() => fail(new Error("scripted serve did not start: " + out)), 30000);
    proc.on("exit", (c) => fail(new Error("scripted serve exited " + c + ": " + out)));
    for (const s of [proc.stdout, proc.stderr]) s.on("data", (d) => { out += d; const m = out.match(/http:\/\/127\.0\.0\.1:\d+/); if (m) { clearTimeout(timer); ok(m[0]); } });
  });
  return { proc, origin };
}
async function liveRun(page, origin, maxAttempts) {
  const viewer = `${origin}/web/index.html?data=${encodeURIComponent("/web/fixtures/workbench.json")}`;
  await page.goto(viewer);
  await page.evaluate(async ([key, n]) => {
    const { csrf } = await (await fetch("/api/session")).json();
    const r = await (await fetch("/api/runs", { method: "POST", headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf, "X-Api-Key": key },
      body: JSON.stringify({ task_id: "cartpole_balance", provider: "anthropic", model: "claude-haiku-5-5", max_attempts: n }) })).json();
    sessionStorage.setItem("robocoder.live", JSON.stringify([{ id: r.run_id, token: r.cancel_token }]));
  }, [KEY, maxAttempts]);
  await page.goto(`${viewer}&r=1#/run/live`);
}

for (const width of [1280, 390]) {
  test(`thinking used the whole token limit, at ${width}px: the box says so and its details open the model output`, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    const { proc, origin } = await start("thinking");
    try {
      await liveRun(page, origin, 1);
      const box = page.locator("#result .callout");
      await expect(box.locator("strong")).toContainText("token limit", { timeout: 60000 });
      await box.locator("summary").click();
      await expect(box.locator("pre")).toContainText("on thinking and wrote no text");
      const link = box.getByRole("button", { name: "Show the model output" });
      await link.click();
      const dialog = page.getByRole("dialog", { name: "Model output, attempt 1" });
      await expect(dialog).toBeVisible();
      await expect(dialog.locator(".mo-stop")).toContainText("The model reached its");
      await expect(dialog).toContainText("1,200 tokens in");
      await expect(dialog).toContainText("claude-haiku-5-5");
      await expect(dialog.locator(".mo-reply")).toContainText("The reply had no text.");
      await expect(dialog.locator(".mo-code")).toContainText("The model used its whole 16000-token limit on thinking and wrote no text");
      await noSideScroll(page);
      if (shots) await page.screenshot({ path: `${shots}/thinking-${width}.png` });
      await page.keyboard.press("Escape");
      await expect(dialog).toHaveCount(0);
      await expect(link).toBeFocused();
    } finally { proc.kill(); }
  });

  test(`a graded attempt at ${width}px: words first, then the reply as text, then the code`, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    await page.addInitScript(() => { window.copied = []; Object.defineProperty(navigator, "clipboard", { value: { writeText: async (t) => { window.copied.push(t); } } }); });
    const { proc, origin } = await start("html");
    try {
      await liveRun(page, origin, 1);
      const button = page.locator("#btn-output");
      await expect(button).toHaveText("Model output", { timeout: 60000 });
      await button.focus();
      await page.keyboard.press("Enter");
      const dialog = page.getByRole("dialog", { name: "Model output, attempt 1" });
      await expect(dialog.locator(".mo-stop")).toHaveText("The model finished its reply.");
      const reply = dialog.locator(".mo-reply pre");
      await expect(reply).toContainText('<img src=x onerror="window.pwned=1">');
      expect(await dialog.locator("img").count()).toBe(0);
      expect(await page.evaluate(() => window.pwned)).toBeUndefined();
      expect(await reply.evaluate((n) => getComputedStyle(n).fontFamily)).toContain("Mono");
      expect(await reply.evaluate((n) => n.scrollHeight > n.clientHeight)).toBe(true); // it scrolls by itself, by keyboard too
      await expect(reply).toHaveAttribute("tabindex", "0");
      await expect(dialog.locator(".mo-code pre")).toContainText("def control");
      await expect(dialog.locator(".mo-code pre")).not.toContainText("onerror");
      await dialog.getByRole("button", { name: "Copy the reply" }).click();
      await expect(dialog.getByRole("status")).toHaveText("Reply copied.");
      expect((await page.evaluate(() => window.copied))[0]).toContain("onerror");
      expect(await page.content()).not.toContain(KEY);
      await noSideScroll(page);
      const b = await dialog.boundingBox();
      expect(b.x >= 0 && b.x + b.width <= width && b.y >= 0 && b.y + b.height <= 844).toBe(true);
      if (shots) await page.screenshot({ path: `${shots}/graded-${width}.png` });
      // Tab goes round the dialog and never reaches the page behind it
      for (let i = 0; i < 12; i++) {
        await page.keyboard.press("Tab");
        expect(await page.evaluate(() => Boolean(document.activeElement.closest("dialog")))).toBe(true);
      }
      await page.keyboard.press("Shift+Tab");
      expect(await page.evaluate(() => Boolean(document.activeElement.closest("dialog")))).toBe(true);
      await dialog.getByRole("button", { name: "Close" }).click();
      await expect(dialog).toHaveCount(0);
      await expect(button).toBeFocused();
    } finally { proc.kill(); }
  });
}

test("the output that cannot be read says so, and the arrow keys do not change the attempt behind the dialog", async ({ page }) => {
  const { proc, origin } = await start("html");
  try {
    await page.route("**/outputs/*", (r) => r.fulfill({ status: 404, json: { error: "not found" } }));
    await liveRun(page, origin, 2);
    await expect(page.locator("#runcard .line")).toContainText("ran out of attempts", { timeout: 60000 });
    await page.locator("#btn-output").click();
    const dialog = page.getByRole("dialog", { name: "Model output, attempt 2" });
    await expect(dialog.getByRole("alert")).toContainText("no longer on the server");
    const before = page.url();
    await page.keyboard.press("ArrowLeft");
    expect(page.url()).toBe(before);
    await expect(dialog).toBeVisible();
  } finally { proc.kill(); }
});

// ---- saved rows: results/ keeps the counts and the code, not the raw reply
const saved = (over) => ({ run_id: "r1", agent: "claude", model: "default", reported_model: "claude-opus-5-6", task: "arm_reach", solved: false, attempts_used: 1, stopped_reason: null, started_at: "2026-12-28T00:00:00Z",
  attempts: [{ attempt: 1, passed: false, failure_reasons: ["x"], message: "seed 1: x", controller_code: "def control(obs, t):\n    return [0]\n", diff_from_previous: "", input_tokens: 1200, output_tokens: 34 }], agent_errors: [], ...over });
async function openSaved(page, row) {
  await page.route("**/web/fixtures/mo.json", (r) => r.fulfill({ json: [row] }));
  await page.goto(`/web/index.html?data=${encodeURIComponent("/web/fixtures/mo.json")}#/run/r1`);
}

test("a saved attempt shows its tokens, model and code, and says that the reply was not saved", async ({ page }) => {
  await openSaved(page, saved());
  await page.locator("#btn-output").click();
  const dialog = page.getByRole("dialog", { name: "Model output, attempt 1" });
  await expect(dialog).toContainText("1,200 tokens in, 34 tokens out");
  await expect(dialog).toContainText("claude-opus-5-6");
  await expect(dialog.locator(".mo-reply")).toContainText("The reply was not saved with this run.");
  await expect(dialog.locator(".mo-code pre")).toContainText("def control");
  await expect(dialog).not.toContainText(/undefined|null|NaN/);
});

test("a saved failed agent call links to its model output from the details", async ({ page }) => {
  const cause = { kind: "bad_reply", headline: "No code.", fix: "Try again.", short: "no code", detail: "raw" };
  await openSaved(page, saved({ attempts: [], attempts_used: 0, stopped_reason: "agent_error", agent_errors: [{ attempt: 1, reason: "agent_failed", message: "agent call failed: nothing came", cause, input_tokens: 5, output_tokens: 6 }] }));
  await page.locator("#agent-error summary").click();
  await page.locator("#agent-error").getByRole("button", { name: "Show the model output" }).click();
  const dialog = page.getByRole("dialog", { name: "Model output, attempt 1" });
  await expect(dialog.locator(".mo-code")).toContainText("nothing came");
  await expect(dialog).toContainText("5 tokens in, 6 tokens out");
});

test("on a phone the button shares a row with the heading of the attempt, so it does not push the video down", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await openSaved(page, saved());
  const [h, b] = [await page.locator("#result h2").boundingBox(), await page.locator("#btn-output").boundingBox()];
  expect(b.y < h.y + h.height && h.y < b.y + b.height && b.x >= h.x + h.width).toBe(true);
  await noSideScroll(page);
});
