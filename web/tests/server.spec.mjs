import { test, expect } from "@playwright/test";
import { symlinkSync, unlinkSync } from "node:fs";
import http from "node:http";
import { resolve } from "node:path";

function rawGet(baseURL, path) {
  const { hostname, port } = new URL(baseURL);
  return new Promise((resolvePromise, reject) => {
    const req = http.request({ hostname, port, path, method: "GET" }, (res) => {
      res.resume();
      res.on("end", () => resolvePromise(res.statusCode));
    });
    req.on("error", reject);
    req.end();
  });
}

test("static server serves allowlisted directories only and blocks repo exposure", async ({ request, baseURL }) => {
  expect((await request.get("/web/index.html")).status()).toBe(200);
  expect((await request.get("/web/")).status()).toBe(200);
  expect((await request.get("/results/index.json")).status()).toBe(200);
  expect((await request.get("/docs/index.html")).status()).toBe(200);

  for (const blocked of [
    "/.git/config",
    "/.venv/pyvenv.cfg",
    "/robocoder/tasks/cartpole_balance/reference_controller.py",
    "/README.md",
    "/",
    "/web/../.git/config",
    "/web/%2e%2e/.git/config",
    "/web/%2e%2e%2f.git%2fconfig",
    "/web/..%5c.git%5cconfig",
    "/web/..\\.git\\config",
    "/web/%E0%A4%A",
  ]) {
    expect(await rawGet(baseURL, blocked), `expected 404 for ${blocked}`).toBe(404);
  }

  const linkPath = resolve(import.meta.dirname, "../.tmp-test-symlink-git-config");
  symlinkSync(resolve(import.meta.dirname, "../../.git/config"), linkPath);
  try {
    expect(await rawGet(baseURL, "/web/.tmp-test-symlink-git-config")).toBe(404);
  } finally {
    unlinkSync(linkPath);
  }
});
