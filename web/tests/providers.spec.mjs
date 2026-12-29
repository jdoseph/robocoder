// Every HTTP provider, on a real `robocoder serve`: #/new lists them all with their models, and #/tasks/new offers each as a drafter.
import { test, expect } from "@playwright/test";
import { spawn } from "node:child_process";
import { resolve } from "node:path";

// provider id: [name on the page, default model]
const PROVIDERS = {
  anthropic: ["Anthropic", /^claude-/],
  openai: ["OpenAI", /^gpt-/],
  google: ["Google Gemini", /^gemini-/],
  xai: ["xAI (Grok)", /^grok-/],
  mistral: ["Mistral", /^mistral-/],
  deepseek: ["DeepSeek", /^deepseek-/],
  groq: ["Groq", /^openai\/gpt-oss-/],
  openrouter: ["OpenRouter", /^[a-z0-9-]+\/[a-z0-9.-]+$/],
};
const KEY = "FAKE-key-for-tests-only-0123456789";
let proc, origin;

test.beforeAll(async () => {
  const repo = resolve(import.meta.dirname, "..", "..");
  proc = spawn(process.env.ROBOCODER_PYTHON || "python3", ["-m", "robocoder.cli", "serve", "--port", "0"], { cwd: repo, env: { ...process.env, PYTHONPATH: repo }, stdio: ["ignore", "pipe", "pipe"] });
  origin = await new Promise((ok, fail) => {
    let out = "";
    const timer = setTimeout(() => fail(new Error("serve did not start: " + out)), 25000);
    proc.on("exit", (c) => fail(new Error(`serve exited ${c}: ${out}`)));
    for (const s of [proc.stdout, proc.stderr]) s.on("data", (d) => { out += d; const m = out.match(/http:\/\/127\.0\.0\.1:\d+(?=\/)/); if (m) { clearTimeout(timer); ok(m[0]); } });
  });
});
test.afterAll(() => proc?.kill());

for (const width of [1280, 390]) {
  test(`${width}px: New run lists every provider by name, each with its own models, and sends the choice`, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    const sent = [];
    await page.route("**/api/runs", (r) => { sent.push([r.request().postDataJSON(), r.request().headers()["x-api-key"]]); return r.fulfill({ status: 400, json: { error: "test" } }); }); // no run is started
    await page.route("**/api/openrouter/models", (r) => r.fulfill({ status: 500, json: {} })); // the server would ask openrouter.ai
    await page.goto(`${origin}/web/index.html#/new`);
    const provider = page.getByLabel("Provider", { exact: true }), model = page.getByLabel("Model", { exact: true });
    const names = Object.values(PROVIDERS).map(([name]) => name);
    await expect(provider).toBeVisible();
    expect((await provider.locator("option").allTextContents()).sort()).toEqual(names.sort());
    const { models } = await (await page.request.get(`${origin}/api/session`)).json();
    for (const [id, [name, first]] of Object.entries(PROVIDERS)) {
      await provider.selectOption({ label: name });
      await expect(provider).toHaveValue(id);
      await expect(model).toHaveValue(first);
      expect(models[id].length).toBeGreaterThan(1);
      await expect(model.locator("option")).toHaveText([...models[id].map((m, i) => (i ? m.label : `${m.label} (default)`)), "Another model"]);
      await page.getByLabel("API key", { exact: true }).fill(KEY);
      await page.getByRole("button", { name: "Start run" }).click();
      await expect.poll(() => sent.length).toBe(1);
      const [[body, key]] = sent.splice(0);
      expect(body).toMatchObject({ provider: id, model: models[id][0].id });
      expect(key).toBe(KEY);
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
  });
}

test("another provider empties the key field: the key belongs to the other one", async ({ page }) => {
  await page.goto(`${origin}/web/index.html#/new`);
  const key = page.getByLabel("API key", { exact: true });
  await key.fill(KEY);
  await page.getByLabel("Model", { exact: true }).selectOption({ index: 1 });
  await expect(key).toHaveValue(KEY);
  await page.getByLabel("Provider", { exact: true }).selectOption("groq");
  await expect(key).toHaveValue("");
});

test("New task offers every provider as a drafter, by name", async ({ page }) => {
  await page.goto(`${origin}/web/index.html#/tasks/new`);
  const drafter = page.getByLabel("Drafted by");
  await expect(drafter).toBeVisible();
  expect((await drafter.locator("option").allTextContents()).sort())
    .toEqual(["Keywords (no API key)", ...Object.values(PROVIDERS).map(([name]) => `${name} model`)].sort());
});
