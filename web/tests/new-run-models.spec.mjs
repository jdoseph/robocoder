// New run form (#/new): the Model list per provider and CLI agent, and errors beside their fields.
import { test, expect } from "@playwright/test";
import { spawn } from "node:child_process";
import { resolve } from "node:path";

const KEY = "sk-ant-test-0123456789abcdefghij";
// Made-up ids, so that a list written into the page's own code cannot pass.
const MODELS = {
  anthropic: [{ id: "ant-one", label: "Ant One" }, { id: "ant-two", label: "Ant Two" }],
  openai: [{ id: "oai-one", label: "Oai One" }, { id: "oai-two", label: "<b>Oai</b> Two" }],
  claude: [{ id: "default", label: "Chosen by Claude Code" }, { id: "big", label: "Big" }],
  agy: [{ id: "default", label: "Chosen by agy" }, { id: "gem-high", label: "Gem High" }],
};

async function open(page, hash = "#/new") {
  const api = { sent: [], errs: [] };
  page.on("pageerror", (e) => api.errs.push(String(e)));
  await page.route("**/api/session", (r) => r.fulfill({ json: { csrf: "c", tasks: ["arm_reach", "block_push"], providers: ["anthropic", "openai"], models: MODELS } }));
  await page.route("**/api/runs", (r) => { api.sent.push(r.request().postDataJSON()); return r.fulfill({ status: 202, json: { run_id: "a".repeat(48), cancel_token: "tok" } }); });
  await page.route("**/api/runs/*/events", (r) => r.fulfill({ contentType: "text/event-stream", body: 'id: 1\nevent: run_finished\ndata: {"solved": false, "attempts_used": 0, "stopped_reason": "cancelled"}\n\n' }));
  await page.goto(`/web/index.html?data=${encodeURIComponent("/web/fixtures/workbench.json")}${hash}`);
  await expect(page.locator("#newrun-form")).toBeVisible();
  return api;
}
const model = (page) => page.getByLabel("Model", { exact: true });
const other = (page) => page.getByLabel("Model id", { exact: true });
const provider = (page) => page.getByLabel("Provider", { exact: true });
const key = (page) => page.getByLabel("API key", { exact: true });
const start = (page) => page.getByRole("button", { name: "Start run" });
const summary = (page) => page.locator(".wf-error-summary");
const options = (page) => model(page).locator("option");

test("the list follows the provider, starts on its default, and the choice is sent", async ({ page }) => {
  const api = await open(page);
  await expect(options(page)).toHaveText(["Ant One (default)", "Ant Two", "Another model"]);
  await expect(model(page)).toHaveValue("ant-one");
  await expect(other(page)).toBeHidden();
  await model(page).selectOption("ant-two");
  await provider(page).selectOption({ label: "OpenAI" });
  await expect(options(page)).toHaveText(["Oai One (default)", "<b>Oai</b> Two", "Another model"]); // markup stays text
  await expect(model(page)).toHaveValue("oai-one");
  await provider(page).selectOption({ label: "Anthropic" });
  await expect(model(page)).toHaveValue("ant-one"); // not the earlier choice
  await provider(page).selectOption("openai");
  await model(page).selectOption("oai-two");
  await key(page).fill(KEY);
  await start(page).click();
  await expect(page).toHaveURL(/#\/run\/live$/);
  expect(api.sent).toEqual([{ task_id: "arm_reach", provider: "openai", model: "oai-two", max_attempts: 5 }]);
  expect(api.errs).toEqual([]);
});

test("#/new?agent=openai opens with that provider's models", async ({ page }) => {
  await open(page, "#/new?agent=openai");
  await expect(model(page)).toHaveValue("oai-one");
});

test("a CLI agent has its own list; its default sends no model", async ({ page }) => {
  const api = await open(page, "#/new?agent=claude");
  await expect(options(page)).toHaveText(["Chosen by Claude Code (default)", "Big", "Another model"]);
  await page.locator("#nr-agent").selectOption("agy");
  await expect(options(page)).toHaveText(["Chosen by agy (default)", "Gem High", "Another model"]);
  await page.locator("#nr-agent").selectOption("");
  await expect(model(page)).toHaveValue("ant-one");
  await page.locator("#nr-agent").selectOption("claude");
  await start(page).click();
  await expect(page).toHaveURL(/#\/run\/live$/);
  expect(api.sent).toEqual([{ task_id: "arm_reach", agent: "claude", max_attempts: 5 }]);
});

test("changing the model takes away its own error and keeps the others", async ({ page }) => {
  await open(page);
  await model(page).selectOption({ label: "Another model" });
  await page.locator("#nr-attempts").fill("20");
  await start(page).click();
  await expect(summary(page).getByRole("link")).toHaveCount(3);
  await model(page).focus();
  await model(page).selectOption("ant-two");
  await expect(summary(page).getByRole("link")).toHaveText(["Enter a number of attempts from 1 to 8.", "Enter your API key."]);
  await expect(model(page)).toBeFocused();
  await expect(page.locator("#nr-key-error")).toBeVisible();
  await page.locator("#nr-advanced > summary").click();
  await page.locator("#nr-agent").selectOption("claude"); // it needs no key
  await expect(page.locator("#nr-key-error")).toHaveCount(0);
  await expect(page.locator("#nr-attempts-error")).toBeVisible();
  await expect(summary(page)).toHaveCount(0); // one is left
});

test("a CLI agent's other model id is explained with the agent's name", async ({ page }) => {
  await open(page, "#/new?agent=claude");
  await model(page).selectOption({ label: "Another model" });
  await other(page).fill("opus 5.5");
  await start(page).click();
  await expect(page.locator("#nr-model-other-error")).toHaveText("A model id has no spaces. Enter it as Claude Code writes it, for example big.");
});

test("a model chosen for a CLI agent is sent", async ({ page }) => {
  const api = await open(page, "#/new?agent=claude");
  await model(page).selectOption("big");
  await start(page).click();
  await expect(page).toHaveURL(/#\/run\/live$/);
  expect(api.sent).toEqual([{ task_id: "arm_reach", agent: "claude", model: "big", max_attempts: 5 }]);
});

test("another model: a name instead of an id is explained beside the field, which gets the focus; then it can be sent", async ({ page }) => {
  const api = await open(page);
  await model(page).selectOption({ label: "Another model" });
  await expect(other(page)).toBeVisible();
  await key(page).fill(KEY);
  const error = page.locator("#nr-model-other-error");
  for (const [typed, text] of [
    ["", "Enter a model id, for example ant-one."],
    ["opus 5.5", "A model id has no spaces. Enter it as Anthropic writes it, for example ant-one."],
    ["modèle", "This is not a model id. Copy it from Anthropic's list of models, for example ant-one."],
    ["m".repeat(65), "This is not a model id. Copy it from Anthropic's list of models, for example ant-one."],
  ]) {
    await other(page).fill(typed);
    await start(page).click();
    await expect(error).toHaveText(text);
    await expect(other(page)).toBeFocused();
    await expect(other(page)).toHaveAttribute("aria-invalid", "true");
    await expect(other(page)).toHaveAccessibleDescription(new RegExp(text.slice(0, 20)));
    await expect(summary(page)).toHaveCount(0); // one error: no summary on top of it
  }
  expect(api.sent).toEqual([]);
  await other(page).fill(" my/model:1 ");
  await start(page).click();
  await expect(page).toHaveURL(/#\/run\/live$/);
  expect(api.sent.map((b) => b.model)).toEqual(["my/model:1"]);
});

test("changing the provider empties the other model id and takes its error away", async ({ page }) => {
  await open(page);
  await model(page).selectOption({ label: "Another model" });
  await other(page).fill("opus 5.5");
  await start(page).click();
  await expect(summary(page)).toBeVisible();
  await provider(page).selectOption("openai");
  await expect(model(page)).toHaveValue("oai-one");
  await expect(summary(page)).toHaveCount(0);
  await expect(page.locator(".wf-field-error")).toHaveText(["Enter your API key."]); // still true
  await expect(page.locator("#newrun-form [aria-invalid]")).toHaveCount(1);
  await model(page).selectOption({ label: "Another model" });
  await expect(other(page)).toHaveValue("");
});

for (const width of [1280, 390]) {
  test(`${width}px: several errors have a summary and one text per field, and the first bad field has the focus`, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    const api = await open(page);
    await page.getByLabel("Attempts", { exact: true }).fill("20");
    await page.keyboard.press("Enter");
    await expect(summary(page).getByRole("link")).toHaveText(["Enter a number of attempts from 1 to 8.", "Enter your API key."]);
    await expect(page.locator("#nr-attempts-error")).toHaveText("Enter a number of attempts from 1 to 8.");
    await expect(page.locator("#nr-key-error")).toHaveText("Enter your API key.");
    await expect(page.locator("#nr-attempts")).toBeFocused();
    await expect(page.locator("#nr-attempts")).toHaveAccessibleDescription(/^How often.*Enter a number of attempts/);
    expect(api.sent).toEqual([]);
    // one column: every field starts at the same left edge, under its own label
    const boxes = await page.locator("#newrun-form > .wf-field:visible").evaluateAll((ns) => ns.map((n) => {
      const l = n.querySelector("label").getBoundingClientRect(), c = n.querySelector("input, select").getBoundingClientRect();
      return [Math.round(l.left), Math.round(c.left), l.bottom <= c.top];
    }));
    expect(boxes.length).toBe(5);
    expect(new Set(boxes.flatMap(([a, b]) => [a, b])).size).toBe(1);
    expect(boxes.every(([, , above]) => above)).toBe(true);
    expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
  });
}

test("robocoder serve: each provider offers real models and the default is sent", async ({ page }) => {
  const repo = resolve(import.meta.dirname, "..", "..");
  const proc = spawn(process.env.ROBOCODER_PYTHON || "python3", ["-m", "robocoder.cli", "serve", "--port", "0"], { cwd: repo, env: { ...process.env, PYTHONPATH: repo }, stdio: ["ignore", "pipe", "pipe"] });
  try {
    const origin = await new Promise((ok, fail) => {
      let out = "";
      const timer = setTimeout(() => fail(new Error("serve did not start: " + out)), 25000);
      proc.on("exit", (c) => fail(new Error(`serve exited ${c}: ${out}`)));
      for (const s of [proc.stdout, proc.stderr]) s.on("data", (d) => { out += d; const m = out.match(/http:\/\/127\.0\.0\.1:\d+(?=\/)/); if (m) { clearTimeout(timer); ok(m[0]); } });
    });
    const sent = [];
    await page.route("**/api/runs", (r) => { sent.push(r.request().postDataJSON()); return r.fulfill({ status: 400, json: { error: "test" } }); }); // no run is started
    await page.goto(`${origin}/web/index.html#/new`);
    await expect(options(page).filter({ hasText: "Claude" })).not.toHaveCount(0);
    await provider(page).selectOption("openai");
    await expect(options(page).filter({ hasText: "Claude" })).toHaveCount(0);
    await expect(model(page)).toHaveValue(/^gpt-/);
    await key(page).fill(KEY);
    await start(page).click();
    await expect.poll(() => sent.length).toBe(1);
    expect(sent[0].model).toBe((await (await page.request.get(`${origin}/api/session`)).json()).models.openai[0].id);
  } finally { proc.kill(); }
});
