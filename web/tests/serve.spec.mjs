import { test, expect } from "@playwright/test";
import { spawn } from "node:child_process";
import { resolve } from "node:path";

// Starts the real `robocoder serve` on a free port and loads the viewer through it.
const python = process.env.ROBOCODER_PYTHON || "python3";
const repo = resolve(import.meta.dirname, "..", "..");
let proc;
let origin;

test.beforeAll(async () => {
  proc = spawn(python, ["-m", "robocoder.cli", "serve", "--port", "0"], {
    cwd: repo,
    env: { ...process.env, PYTHONPATH: repo },
    stdio: ["ignore", "pipe", "pipe"],
  });
  origin = await new Promise((ok, fail) => {
    let out = "";
    const timer = setTimeout(() => fail(new Error("serve did not start: " + out)), 30000);
    proc.on("exit", (c) => fail(new Error("serve exited " + c + ": " + out)));
    for (const s of [proc.stdout, proc.stderr]) s.on("data", (d) => {
      out += d;
      const m = out.match(/http:\/\/127\.0\.0\.1:(\d+)\//);
      if (m) { clearTimeout(timer); ok(`http://127.0.0.1:${m[1]}`); }
    });
  });
});

test.afterAll(() => proc?.kill());

test("viewer loads through robocoder serve with no console errors or CSP violations", async ({ page }) => {
  const problems = [];
  page.on("console", (m) => { if (m.type() === "error" || m.type() === "warning") problems.push(m.text()); });
  page.on("pageerror", (e) => problems.push(String(e)));
  // navigating away aborts an in-flight clip download (net::ERR_ABORTED); that is not a server failure
  page.on("requestfailed", (r) => { if (!(r.url().endsWith(".mp4") && /ABORTED/.test(r.failure()?.errorText ?? ""))) problems.push("failed " + r.url()); });
  await page.goto(`${origin}/web/index.html?data=${encodeURIComponent("/web/fixtures/index.json")}` + "#/details");
  await expect(page.locator("#leaderboard tbody tr")).toHaveCount(2);
  await page.locator("#matrix a", { hasText: "✓ 2 att" }).click();
  await expect(page.locator(".attempts button")).toHaveCount(2);
  await page.locator('button[data-attempt="2"]').click();
  await expect(page.locator("#diff .add")).toContainText("pole_angle");
  await page.goto(`${origin}/web/index.html#/play`);
  await expect(page.locator("#play-banner")).toBeVisible();
  expect(problems).toEqual([]);
});

test("serve sends the security headers and refuses repo files", async ({ request }) => {
  const r = await request.get(`${origin}/web/index.html`);
  expect(r.headers()["content-security-policy"]).toContain("default-src 'self'");
  expect(r.headers()["x-content-type-options"]).toBe("nosniff");
  for (const p of ["/.git/config", "/.robocoder/heldout_salt", "/README.md", "/web/../.git/config", "/robocoder/serve.py"]) {
    expect((await request.get(`${origin}${p}`)).status()).toBeGreaterThanOrEqual(400);
  }
});

test("mutating requests: same-origin with CSRF passes the guards (then fails validation: 400), cross-origin and tokenless are rejected", async ({ page, baseURL }) => {
  await page.goto(`${origin}/web/index.html` + "#/details");
  const result = await page.evaluate(async () => {
    const { csrf } = await (await fetch("/api/session")).json();
    const post = async (headers) => (await fetch("/api/runs", { method: "POST", headers, body: "{}" })).status;
    return {
      noToken: await post({ "Content-Type": "application/json" }),
      badType: await post({ "Content-Type": "text/plain", "X-CSRF-Token": csrf }),
      ok: await post({ "Content-Type": "application/json", "X-CSRF-Token": csrf }),
    };
  });
  expect(result).toEqual({ noToken: 403, badType: 415, ok: 400 });

  // A page on a different origin (the static dev server) cannot drive or read the API.
  const evil = await page.context().newPage();
  await evil.goto(`${baseURL}/web/index.html`);
  const cross = await evil.evaluate(async (target) => {
    try {
      const r = await fetch(`${target}/api/runs`, { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
      return "status " + r.status;
    } catch (e) { return "blocked"; }
  }, origin);
  expect(cross).toBe("blocked");
  const read = await evil.evaluate(async (target) => {
    try { await (await fetch(`${target}/api/session`)).json(); return "read"; } catch (e) { return "blocked"; }
  }, origin);
  expect(read).toBe("blocked");
});
