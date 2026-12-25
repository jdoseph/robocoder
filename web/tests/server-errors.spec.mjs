// web/server.mjs: 404 only for a missing file, 403 for no permission, 500 for the rest (#128).
import { test, expect } from "@playwright/test";
import { spawn } from "node:child_process";
import { chmodSync, mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

const port = String(Number(process.env.PW_PORT || 4173) + 2000);
const origin = `http://localhost:${port}`;
const isRoot = process.getuid?.() === 0; // root can read a chmod 000 file
let root;
let proc;

test.beforeAll(async () => {
  root = mkdtempSync(join(tmpdir(), "robocoder_server_errors_"));
  symlinkSync(resolve(import.meta.dirname, ".."), join(root, "web"));
  // the flag keeps the symlinked web/ as the script's place, so web/server.mjs serves the temporary root
  proc = spawn(process.execPath, ["--preserve-symlinks-main", join(root, "web", "server.mjs")], { env: { ...process.env, PORT: port }, stdio: ["ignore", "pipe", "inherit"] });
  await new Promise((ok, fail) => {
    proc.stdout.once("data", ok);
    proc.once("exit", (c) => fail(new Error(`server exited ${c}`)));
  });
});
test.beforeEach(() => {
  mkdirSync(join(root, "results"));
  writeFileSync(join(root, "results", "index.json"), "[]");
});
test.afterEach(() => {
  chmodSync(join(root, "results"), 0o755);
  rmSync(join(root, "results"), { recursive: true, force: true });
});
test.afterAll(() => {
  proc?.kill();
  if (root) rmSync(root, { recursive: true, force: true });
});

const status = async (request, path) => (await request.get(origin + path)).status();

test("a missing file is 404", async ({ request }) => {
  expect(await status(request, "/results/index.json")).toBe(200);
  symlinkSync("nowhere.json", join(root, "results", "gone.json"));
  for (const path of ["/results/none.json", "/results/gone.json", "/results/no/such.json", "/results/index.json/x", "/docs/index.html", `/results/${"a".repeat(300)}`]) {
    expect(await status(request, path), path).toBe(404);
  }
});

test("an unreadable file is 403, and the web app shows a load error", async ({ page, request }) => {
  test.skip(isRoot, "root can read a chmod 000 file");
  chmodSync(join(root, "results", "index.json"), 0);
  expect(await status(request, "/results/index.json")).toBe(403);
  await page.goto(`${origin}/web/index.html`);
  await expect(page.locator("#load-error")).toHaveText("Could not load results: 403 /results/index.json");
});

test("a file in an unreadable directory is 403", async ({ request }) => {
  test.skip(isRoot, "root can read a chmod 000 directory");
  chmodSync(join(root, "results"), 0);
  expect(await status(request, "/results/index.json")).toBe(403);
});

test("a file that cannot be opened for another reason is 500", async ({ request }) => {
  symlinkSync("loop.json", join(root, "results", "loop.json"));
  expect(await status(request, "/results/loop.json")).toBe(500);
});
