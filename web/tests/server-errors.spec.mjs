// web/server.mjs: 404 only for a missing file, 403 for no permission, 500 for the rest (#128).
// A dotfile is refused with 404, as in `robocoder serve` (#132).
import { test, expect } from "@playwright/test";
import { spawn } from "node:child_process";
import { chmodSync, mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import http from "node:http";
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

// http.get sends the path as it is; the request fixture would resolve "." and ".." first
const rawStatus = (path) => new Promise((ok, fail) => {
  http.get({ hostname: "localhost", port, path }, (res) => ok(res.resume().statusCode)).on("error", fail);
});

test("a path with a segment that starts with a dot is 404", async () => {
  mkdirSync(join(root, "results", ".dir"));
  writeFileSync(join(root, "results", ".dir", "a.json"), "[]");
  writeFileSync(join(root, "results", ".hidden"), "x");
  writeFileSync(join(root, "results", "a..b.json"), "[]");
  for (const path of ["/results/index.json", "/results/index.json?v=.1", "/results/a..b.json", "/web/"]) {
    expect(await rawStatus(path), path).toBe(200);
  }
  for (const path of [
    "/web/.gitignore", "/results/.hidden", "/results/%2ehidden", "/results/%2Ehidden", "/results/.dir/a.json", "/results/%2edir%2fa.json", "/results%2f.hidden",
    "/results/./index.json", "/results/%2e/index.json", "/results/x/../index.json", "/results/x/%2e%2e/index.json",
  ]) {
    expect(await rawStatus(path), path).toBe(404);
  }
});

test("a symlink to a dotfile or into a dot-directory is 404", async () => {
  mkdirSync(join(root, "results", ".dir"));
  writeFileSync(join(root, "results", ".dir", "a.json"), "[]");
  writeFileSync(join(root, "results", ".hidden"), "x");
  symlinkSync(".hidden", join(root, "results", "file.json"));
  symlinkSync(".dir/a.json", join(root, "results", "inner.json"));
  symlinkSync(".dir", join(root, "results", "dir"));
  symlinkSync("index.json", join(root, "results", "plain.json"));
  expect(await rawStatus("/results/plain.json")).toBe(200);
  for (const path of ["/results/file.json", "/results/inner.json", "/results/dir/a.json"]) {
    expect(await rawStatus(path), path).toBe(404);
  }
});

test("an unreadable dotfile is 404, not 403", async () => {
  test.skip(isRoot, "root can read a chmod 000 file");
  writeFileSync(join(root, "results", ".hidden"), "x", { mode: 0 });
  symlinkSync(".hidden", join(root, "results", "file.json"));
  expect(await rawStatus("/results/.hidden")).toBe(404);
  expect(await rawStatus("/results/file.json")).toBe(404);
});
