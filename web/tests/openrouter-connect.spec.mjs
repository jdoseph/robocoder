// New run form (#/new): the Connect OpenRouter card. openrouter.ai is never called: its page and the server's token exchange are stubs.
import { test, expect } from "@playwright/test";
import { spawn } from "node:child_process";
import { mkdtempSync, existsSync, readFileSync, rmSync, statSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

const MODELS = { anthropic: [{ id: "ant-one", label: "Ant One" }], openrouter: [{ id: "openai/two", label: "Two" }, { id: "x/static", label: "Static" }] };
const LIVE = { live: true, groups: [{ maker: "Anthropic (Claude)", models: [{ id: "anthropic/one", label: "One" }] }, { maker: "OpenAI (GPT)", models: [{ id: "openai/new", label: "<b>New</b>" }, { id: "openai/two", label: "Two" }] }] };

async function open(page, { connected = false, available = true, keptIn = "file", hash = "#/new", models = LIVE } = {}) {
  const api = { sent: [], posts: [], errs: [], connected, connect: (r) => r.fulfill({ json: { auth_url: "https://openrouter.ai/auth?state=s" } }) };
  page.on("pageerror", (e) => api.errs.push(String(e)));
  await page.route("**/api/session", (r) => r.fulfill({ json: { csrf: api.csrf ?? "c", tasks: ["arm_reach", "block_push"], providers: ["anthropic", "openrouter"], models: MODELS, openrouter: { available, connected: api.connected, kept_in: api.connected ? keptIn : null } } }));
  await page.route("**/api/openrouter/models", (r) => (models ? r.fulfill({ json: models }) : r.fulfill({ status: 500, json: { error: "server error" } })));
  await page.route("**/api/openrouter/connect", (r) => { api.posts.push(["connect", r.request().headers()["x-csrf-token"], r.request().postData()]); return api.connect(r); });
  await page.route("**/api/openrouter/disconnect", (r) => { api.posts.push(["disconnect", r.request().headers()["x-csrf-token"], r.request().postData()]); api.connected = false; return r.fulfill({ json: { connected: false } }); });
  await page.route("https://openrouter.ai/**", (r) => r.fulfill({ contentType: "text/html", body: "<title>OpenRouter stub</title>" }));
  await page.route("**/api/runs", (r) => { api.sent.push([r.request().postDataJSON(), r.request().headers()["x-api-key"]]); return r.fulfill({ status: 202, json: { run_id: "a".repeat(48), cancel_token: "tok" } }); });
  await page.route("**/api/runs/*/events", (r) => r.fulfill({ contentType: "text/event-stream", body: 'id: 1\nevent: run_finished\ndata: {"solved": false, "attempts_used": 0, "stopped_reason": "cancelled"}\n\n' }));
  await page.goto(`/web/index.html?data=${encodeURIComponent("/web/fixtures/workbench.json")}${hash}`);
  await expect(page.locator("#newrun-form")).toBeVisible();
  return api;
}
const card = (page) => page.getByRole("group", { name: "OpenRouter" });
const connectButton = (page) => card(page).getByRole("button", { name: "Connect OpenRouter" });
const provider = (page) => page.getByLabel("Provider", { exact: true });
const model = (page) => page.getByLabel("Model", { exact: true });

for (const width of [1440, 390]) {
  test(`${width}px: connect goes to OpenRouter; the card fits and is reachable by keyboard`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    const api = await open(page);
    await expect(connectButton(page)).toBeVisible();
    const box = await connectButton(page).boundingBox();
    expect(box.height).toBeGreaterThanOrEqual(44);
    expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
    await connectButton(page).focus();
    await page.keyboard.press("Enter");
    await expect(page).toHaveURL("https://openrouter.ai/auth?state=s");
    expect(api.posts).toEqual([["connect", "c", "{}"]]);
    expect(api.errs).toEqual([]);
  });

  test(`${width}px: connected, a run needs no key and sends none; disconnect asks for a key again`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    const api = await open(page, { connected: true, hash: "#/new?agent=openrouter&openrouter=connected" });
    await expect(card(page)).toContainText("OpenRouter connected");
    await expect(card(page).getByRole("status")).toContainText("OpenRouter is connected");
    await expect(page).toHaveURL(/#\/new\?agent=openrouter$/); // a reload does not say it again
    await expect(provider(page)).toHaveValue("openrouter");
    await expect(page.locator("#nr-key")).not.toHaveAttribute("required");
    await expect(page.locator("#nr-key-hint")).toContainText("your OpenRouter account");
    expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
    await page.getByRole("button", { name: "Start run" }).click();
    await expect(page).toHaveURL(/#\/run\/live$/);
    expect(api.sent).toEqual([[{ task_id: "arm_reach", provider: "openrouter", model: "openai/two", max_attempts: 5 }, undefined]]);
    await page.goBack();
    await card(page).getByRole("button", { name: "Disconnect" }).click();
    await expect(connectButton(page)).toBeFocused();
    await expect(card(page).getByRole("status")).toContainText("deleted from this computer");
    await expect(page.locator("#nr-key")).toHaveAttribute("required");
    expect(api.posts).toEqual([["disconnect", "c", "{}"]]);
  });
}

for (const [keptIn, text] of [["macos_keychain", "The key is kept in two halves: one in your macOS Keychain, one in a file only you can read. One half alone is useless."], ["secret_service", "The key is kept in two halves: one in your system keyring, one in a file only you can read. One half alone is useless."],
  ["file", "The key is kept in a file in your config folder that only you can read."], ["<b>x</b>", "The key is kept on this computer only."]]) {
  test(`the card says where the key is kept: ${keptIn}`, async ({ page }) => {
    await open(page, { connected: true, keptIn });
    await expect(card(page).locator("p.hint")).toHaveText(`Runs with OpenRouter need no key here. ${text}`);
  });
}

test("a server restarted with a keychain: the card says the new place", async ({ page }) => {
  const api = await open(page, { connected: true });
  await expect(card(page)).toContainText("in a file");
  api.csrf = "new";
  await page.route("**/api/session", (r) => r.fulfill({ json: { csrf: "new", tasks: ["arm_reach"], providers: ["anthropic", "openrouter"], models: MODELS, openrouter: { available: true, connected: true, kept_in: "macos_keychain" } } }));
  await page.route("**/api/runs", (r) => r.fulfill({ status: 403, json: { error: "forbidden" } }));
  await page.getByRole("button", { name: "Start run" }).click();
  await expect(card(page)).toContainText("in your macOS Keychain");
});

test("the models come grouped by maker, with the usual default; markup stays text", async ({ page }) => {
  await open(page);
  await provider(page).selectOption("openrouter");
  await expect(model(page).locator("optgroup")).toHaveCount(2);
  expect(await model(page).locator("optgroup").evaluateAll((gs) => gs.map((g) => [g.label, ...[...g.children].map((o) => o.textContent)])))
    .toEqual([["Anthropic (Claude)", "One"], ["OpenAI (GPT)", "<b>New</b>", "Two (default)"]]);
  await expect(model(page)).toHaveValue("openai/two");
  await expect(page.locator("#nr-model-hint")).toHaveText("3 models from OpenRouter.");
  await provider(page).selectOption("anthropic");
  await expect(model(page).locator("option")).toHaveText(["Ant One (default)", "Another model"]);
  await expect(page.locator("#nr-model-hint")).toBeHidden();
});

test("a list that arrives late keeps the model already chosen", async ({ page }) => {
  let release;
  const held = new Promise((ok) => { release = ok; });
  await open(page);
  await page.route("**/api/openrouter/models", async (r) => { await held; await r.fulfill({ json: { live: true, groups: [{ maker: "X", models: [{ id: "x/static", label: "S" }, { id: "x/z", label: "Z" }] }] } }); });
  await provider(page).selectOption("openrouter");
  await model(page).selectOption("x/static");
  release();
  await expect(model(page).locator("optgroup")).toHaveCount(1);
  await expect(model(page)).toHaveValue("x/static");
});

test("without a list the built-in models stay", async ({ page }) => {
  await open(page, { models: null });
  await provider(page).selectOption("openrouter");
  await expect(page.locator("#nr-model-hint")).toContainText("could not be loaded");
  await expect(model(page).locator("option")).toHaveText(["Two (default)", "Static", "Another model"]);
});

for (const [word, text] of [["failed", "did not finish"], ["cancelled", "not connected"], ["not_saved", "could not be saved"]]) {
  test(`back from OpenRouter with "${word}" is explained`, async ({ page }) => {
    await open(page, { hash: `#/new?agent=openrouter&openrouter=${word}` });
    await expect(card(page).getByRole("alert")).toContainText(text);
    await expect(connectButton(page)).toBeVisible();
  });
}

test("an unknown outcome in the address shows nothing", async ({ page }) => {
  await open(page, { hash: "#/new?agent=openrouter&openrouter=<b>x</b>" });
  await expect(card(page)).not.toContainText("<b>");
  await expect(card(page).getByRole("alert")).toBeHidden();
});

test("a non-loopback server explains why there is no button", async ({ page }) => {
  await open(page, { available: false });
  await expect(card(page)).toContainText("--allow-non-loopback");
  await expect(connectButton(page)).toHaveCount(0);
});

test("a restarted server gets the new token; an address that is not OpenRouter's is not opened", async ({ page }) => {
  const api = await open(page);
  api.csrf = "new";
  api.connect = (r) => (r.request().headers()["x-csrf-token"] === "new" ? r.fulfill({ json: { auth_url: "https://evil.test/auth?" } }) : r.fulfill({ status: 403, json: { error: "forbidden" } }));
  await connectButton(page).click();
  await expect(card(page).getByRole("alert")).toContainText("could not be opened");
  expect(api.posts.map((p) => p[1])).toEqual(["c", "new"]);
  await expect(page).toHaveURL(/#\/new$/);
});

test("robocoder serve: the whole flow with a stubbed OpenRouter, back on the form with the task kept", async ({ page }) => {
  const repo = resolve(import.meta.dirname, "..", ".."), cfg = mkdtempSync(join(tmpdir(), "rc-cfg-"));
  const KEY = "sk-or-v1-CANARY0123456789abcdefCANARY";
  const code = `import json
from robocoder.serve import make_server
def transport(url, headers, body, timeout):
    if url.endswith("/auth/keys"):
        assert json.loads(body)["code"] == "stub-code"
        return 200, json.dumps({"key": "${KEY}"}).encode()
    return 500, b""
s = make_server(port=0, transport=transport)
print("up http://127.0.0.1:%d/" % s.server_address[1], flush=True)
s.serve_forever()`;
  const proc = spawn(process.env.ROBOCODER_PYTHON || "python3", ["-c", code], { cwd: repo, env: { ...process.env, PYTHONPATH: repo, XDG_CONFIG_HOME: cfg }, stdio: ["ignore", "pipe", "pipe"] });
  let out = "";
  try {
    const origin = await new Promise((ok, fail) => {
      const timer = setTimeout(() => fail(new Error("no start: " + out)), 25000);
      proc.on("exit", (c) => fail(new Error(`exited ${c}: ${out}`)));
      for (const s of [proc.stdout, proc.stderr]) s.on("data", (d) => { out += d; const m = out.match(/up (http:\/\/127\.0\.0\.1:\d+)\//); if (m) { clearTimeout(timer); ok(m[1]); } });
    });
    const answers = [];
    page.on("response", async (r) => { if (r.url().includes("/api/")) answers.push(r.url() + JSON.stringify(r.headers()) + await r.text().catch(() => "")); });
    await page.route("https://openrouter.ai/auth?*", (r) => {
      const q = new URL(r.request().url()).searchParams;
      return r.fulfill({ status: 302, headers: { Location: `${q.get("callback_url")}?code=stub-code&state=${q.get("state")}` } });
    });
    await page.goto(`${origin}/web/index.html#/new`);
    await page.locator("#nr-task").selectOption("block_push");
    await connectButton(page).click();
    await expect(card(page)).toContainText("OpenRouter connected");
    expect(page.url()).toBe(`${origin}/web/index.html#/new?agent=openrouter`);
    await expect(page.locator("#nr-task")).toHaveValue("block_push");
    await expect(card(page)).toContainText("in a file in your config folder"); // the specs run with ROBOCODER_KEYCHAIN=off
    const file = join(cfg, "robocoder", "openrouter.json");
    expect(JSON.parse(readFileSync(file, "utf8")).key).toBe(KEY);
    expect(statSync(file).mode & 0o777).toBe(0o600);
    await card(page).getByRole("button", { name: "Disconnect" }).click();
    await expect(connectButton(page)).toBeVisible();
    expect(existsSync(file)).toBe(false);
    expect(answers.join() + out + await page.content() + await page.evaluate(() => JSON.stringify([{ ...sessionStorage }, { ...localStorage }]))).not.toContain(KEY);
    expect(out).not.toContain("stub-code");
  } finally { proc.kill(); rmSync(cfg, { recursive: true, force: true }); }
});
