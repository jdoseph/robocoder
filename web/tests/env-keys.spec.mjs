// New run form (#/new) when `robocoder serve --use-env-keys` has a key of its own for some providers.
import { test, expect } from "@playwright/test";
import { spawn } from "node:child_process";
import { resolve } from "node:path";

const KEY = "sk-ant-test-0123456789abcdefghij";
const HINT = "uses the server's key";
const accept = (r) => r.fulfill({ status: 202, json: { run_id: "a".repeat(48), cancel_token: "tok" } });

async function open(page, env_keys) {
  const api = { post: accept, sent: [], session: { csrf: "csrf-1", tasks: ["arm_reach"], providers: ["anthropic", "openai"], env_keys } };
  await page.route("**/api/session", (r) => r.fulfill({ json: api.session }));
  await page.route("**/api/runs", (r) => {
    api.sent.push({ body: r.request().postDataJSON(), key: r.request().headers()["x-api-key"] });
    return api.post(r);
  });
  await page.route("**/api/runs/*/events", (r) => r.fulfill({ contentType: "text/event-stream", body: 'id: 1\nevent: run_finished\ndata: {"solved": false, "attempts_used": 0, "stopped_reason": "cancelled"}\n\n' }));
  await page.goto(`/web/index.html?data=${encodeURIComponent("/web/fixtures/workbench.json")}#/new`);
  await expect(page.locator("#newrun-form")).toBeVisible();
  return api;
}
const form = (page) => page.locator("#newrun-form");
const key = (page) => page.locator("#nr-key");
const start = (page) => page.getByRole("button", { name: "Start run" });

test("a provider with a server key needs no key in the form, and none is sent", async ({ page }) => {
  const api = await open(page, { anthropic: true, openai: false });
  await expect(form(page)).toContainText(HINT);
  await expect(key(page)).not.toHaveAttribute("required");
  await expect(key(page)).toBeEnabled();
  await expect(page.locator("#nr-agent option").first()).toHaveText("The provider above, with the server's key");
  await page.locator("#nr-model-other").fill("m1");
  await start(page).click();
  await expect(page).toHaveURL(/#\/run\/live$/);
  expect(api.sent).toEqual([{ body: { task_id: "arm_reach", provider: "anthropic", model: "m1", max_attempts: 5 }, key: undefined }]);
});

test("a key typed in the form is sent and wins over the server's", async ({ page }) => {
  const api = await open(page, { anthropic: true, openai: false });
  await page.locator("#nr-model-other").fill("m1");
  await key(page).fill(KEY);
  await expect(page.locator("#nr-agent option").first()).toHaveText("The provider above, with your API key");
  await start(page).click();
  await expect(page).toHaveURL(/#\/run\/live$/);
  expect(api.sent.map((s) => s.key)).toEqual([KEY]);
});

test("a provider without a server key still needs one, also after changing the provider or agent", async ({ page }) => {
  const api = await open(page, { anthropic: true, openai: false });
  await page.locator("#nr-provider").selectOption("openai");
  await expect(form(page)).not.toContainText(HINT);
  await expect(key(page)).toHaveAttribute("required");
  await page.locator("#nr-model-other").fill("m1");
  await start(page).click();
  await expect(page.locator("#nr-key-error")).toHaveText("Enter your API key.");
  expect(api.sent).toEqual([]);
  await page.locator("#nr-provider").selectOption("anthropic");
  await expect(form(page)).toContainText(HINT);
  await page.locator("#nr-advanced > summary").click();
  await page.locator("#nr-agent").selectOption("claude");
  await expect(form(page)).not.toContainText(HINT);
  await expect(form(page)).toContainText("Not needed: claude uses its own login on this computer.");
});

for (const [name, env] of [["no env_keys (an older server)", undefined], ["env_keys all false (no flag)", { anthropic: false, openai: false }], ["a value that is not true", { anthropic: "yes" }]]) {
  test(`${name}: the key stays required`, async ({ page }) => {
    const api = await open(page, env);
    await expect(form(page)).not.toContainText(HINT);
    await expect(form(page)).toContainText("Kept in this tab only and sent only in a request header.");
    await expect(key(page)).toHaveAttribute("required");
    await page.locator("#nr-model-other").fill("m1");
    await start(page).click();
    await expect(page.locator("#nr-key-error")).toHaveText("Enter your API key.");
    expect(api.sent).toEqual([]);
  });
}

test("a server restarted without the flag: the form asks for the key instead of sending the run again without one", async ({ page }) => {
  const api = await open(page, { anthropic: true, openai: false });
  api.post = (r) => (r.request().headers()["x-csrf-token"] === "csrf-2" ? accept(r) : r.fulfill({ status: 403, json: { error: "forbidden" } }));
  api.session = { ...api.session, csrf: "csrf-2", env_keys: { anthropic: false, openai: false } };
  await page.locator("#nr-model-other").fill("m1");
  await start(page).click();
  await expect(form(page).getByRole("alert")).toHaveText("The server was restarted and has no key for anthropic now. Enter your API key, then try again.");
  await expect(key(page)).toHaveAttribute("required");
  expect(api.sent.length).toBe(1);
  await key(page).fill(KEY);
  await start(page).click();
  await expect(page).toHaveURL(/#\/run\/live$/);
  expect(api.sent.map((s) => s.key)).toEqual([undefined, KEY]);
});

test("real server: `robocoder serve --use-env-keys` turns the hint on, and the key never reaches the browser", async ({ page }) => {
  const canary = "sk-ant-api03-WEBCANARY0123456789abcdef";
  const repo = resolve(import.meta.dirname, "..", "..");
  const env = { ...process.env, PYTHONPATH: repo, ANTHROPIC_API_KEY: canary };
  delete env.OPENAI_API_KEY;
  const proc = spawn(process.env.ROBOCODER_PYTHON || "python3", ["-m", "robocoder.cli", "serve", "--port", "0", "--use-env-keys"], { cwd: repo, env, stdio: ["ignore", "pipe", "pipe"] });
  let out = "";
  try {
    const origin = await new Promise((ok, fail) => {
      const timer = setTimeout(() => fail(new Error("serve did not start: " + out)), 25000);
      proc.on("exit", (c) => fail(new Error(`serve exited ${c}: ${out}`)));
      for (const s of [proc.stdout, proc.stderr]) s.on("data", (d) => {
        out += d;
        const m = out.match(/http:\/\/127\.0\.0\.1:\d+(?=\/)/);
        if (m) { clearTimeout(timer); ok(m[0]); }
      });
    });
    const bodies = [];
    page.on("response", (r) => { if (r.url().includes("/api/")) bodies.push(r.text()); });
    await page.goto(`${origin}/web/index.html#/new`);
    await expect(form(page)).toContainText(HINT);
    await page.locator("#nr-provider").selectOption("openai");
    await expect(form(page)).not.toContainText(HINT);
    const seen = (await Promise.all(bodies)).join("\n");
    expect(seen).toContain('"env_keys"');
    expect(seen + await page.content() + out).not.toContain("WEBCANARY");
  } finally {
    proc.kill();
  }
});
