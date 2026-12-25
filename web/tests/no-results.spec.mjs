// A fresh install has no results/index.json (#127): that is "no runs yet", not a load error. Real errors still show.
import { test, expect } from "@playwright/test";
import { spawn } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

const python = process.env.ROBOCODER_PYTHON || "python3";
const repo = resolve(import.meta.dirname, "..", "..");
const SERVE = "import sys; from pathlib import Path; from robocoder.serve import make_server\n"
  + "s = make_server(root=Path(sys.argv[1]), port=0); print(f'http://127.0.0.1:{s.server_address[1]}', flush=True); s.serve_forever(poll_interval=0.05)";
test.use({ reducedMotion: "reduce", actionTimeout: 10000 });

let root;
let proc;
let origin;
async function start(cmd, args, env, ready) {
  const p = spawn(cmd, args, { cwd: root, env: { ...process.env, ...env }, stdio: ["ignore", "pipe", "pipe"] });
  const found = await new Promise((ok, fail) => {
    let out = "";
    const timer = setTimeout(() => { p.kill(); fail(new Error("server did not start: " + out)); }, 30000);
    p.on("exit", (c) => { clearTimeout(timer); fail(new Error(`server exited ${c}: ${out}`)); });
    for (const s of [p.stdout, p.stderr]) s.on("data", (d) => { out += d; const m = out.match(ready); if (m) { clearTimeout(timer); ok(m[0]); } });
  });
  return [p, found];
}
test.beforeAll(async () => {
  root = mkdtempSync(join(tmpdir(), "robocoder_no_results_"));
  symlinkSync(join(repo, "web"), join(root, "web"));
  [proc, origin] = await start(python, ["-c", SERVE, root], { PYTHONPATH: repo }, /http:\/\/127\.0\.0\.1:\d+/);
});
test.afterEach(() => rmSync(join(root, "results"), { recursive: true, force: true }));
test.afterAll(async () => {
  if (proc && proc.exitCode === null) { const gone = new Promise((r) => proc.once("exit", r)); proc.kill(); await gone; }
  if (root) rmSync(root, { recursive: true, force: true });
});

const noRuns = async (page) => {
  await expect(page.locator("#no-runs h1")).toHaveText("No runs yet.");
  await expect(page.locator("#no-runs").getByRole("link", { name: "New run" })).toBeVisible();
  await expect(page.locator("#no-runs").getByRole("button", { name: "Try a demo" })).toBeVisible();
  await expect(page.locator("#source"), "says that the file is missing").toHaveText("no results/index.json");
  await expect(page.locator("#load-error")).toHaveCount(0);
};

test("robocoder serve without results: from the empty runs page to a running demo", async ({ page }) => {
  await page.goto(`${origin}/web/index.html`);
  await noRuns(page);
  await page.getByRole("button", { name: "Try a demo" }).click();
  await expect(page).toHaveURL(/#\/start$/);
  await page.locator('[data-route="start"]').getByRole("button", { name: "Try a demo" }).click();
  await expect(page).toHaveURL(/#\/run\/live$/);
  await expect(page.locator("#runcard h1")).toHaveText("cartpole_balance");
});

for (const [hash, sel] of [["#/start", '[data-route="start"] h1'], ["#/new", "#nr-task"], ["#/jobs", '[data-route="jobs"] h1'], ["#/tasks", '[data-route="tasks"] h1'], ["#/leaderboard", "h1"], ["#/details", "#ranking-empty"]]) {
  test(`robocoder serve without results: ${hash} opens`, async ({ page }) => {
    const errs = [];
    page.on("pageerror", (e) => errs.push(String(e)));
    await page.goto(`${origin}/web/index.html${hash}`);
    await expect(page.locator(sel).first()).toBeVisible();
    await expect(page.locator("#load-error, #render-error")).toHaveCount(0);
    expect(errs).toEqual([]);
  });
}

test("the static server without results shows no runs too", async ({ page }) => {
  const port = String(Number(process.env.PW_PORT || 4173) + 1000);
  // the flag keeps the symlinked web/ as the script's place, so web/server.mjs serves the root without results
  const [p] = await start(process.execPath, ["--preserve-symlinks-main", join(root, "web", "server.mjs")], { PORT: port }, /serving/);
  try {
    expect((await page.request.get(`http://localhost:${port}/results/index.json`)).status()).toBe(404);
    await page.goto(`http://localhost:${port}/web/index.html`);
    await noRuns(page);
  } finally { p.kill(); }
});

test("bad JSON in results/index.json is still a load error", async ({ page }) => {
  mkdirSync(join(root, "results"));
  for (const [body, text] of [["[{", /^Could not load results: .*JSON/], ["{}", "Could not load results: index is not a list"]]) {
    writeFileSync(join(root, "results", "index.json"), body);
    await page.goto(`${origin}/web/index.html`);
    await expect(page.locator("#load-error")).toHaveText(text);
    await page.goto("about:blank");
  }
});

test("a wrong ?data= is still a load error, also when it names the default file", async ({ page }) => {
  for (const data of ["/web/fixtures/missing.json", "../results/index.json", "https://example.com/x.json"]) {
    await page.goto(`${origin}/web/index.html?data=${encodeURIComponent(data)}#/start`);
    await expect(page.locator("#load-error"), data).toHaveText(/^Could not load results: /);
    await page.goto("about:blank");
  }
});

test("a refused or failed read of the default file, or no answer, is still a load error", async ({ page }) => {
  for (const status of [403, 500, 0]) {
    await page.route("**/results/index.json", (r) => (status ? r.fulfill({ status, body: "x" }) : r.abort()));
    await page.goto(`${origin}/web/index.html`);
    await expect(page.locator("#load-error"), String(status)).toHaveText(status ? `Could not load results: ${status} /results/index.json` : /^Could not load results: /);
    await page.unrouteAll();
    await page.goto("about:blank");
  }
});
