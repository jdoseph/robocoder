// New run form v2 (#/new, docs/WEB_FIRST.md W4b): several tasks, trials and the CLI agents, against a fake API on the static server.
import { test, expect } from "@playwright/test";

const at = (hash) => `/web/index.html?data=${encodeURIComponent("/web/fixtures/workbench.json")}${hash}`;
const TASKS = ["cartpole_balance", "arm_reach", "block_push"];
// A CLI agent has a default model. The providers have no list here, so the form shows the model id field (new-run-models.spec.mjs has lists).
const MODELS = { claude: [{ id: "default", label: "Default" }, { id: "opus", label: "Opus" }], agy: [{ id: "default", label: "Default" }], grok: [{ id: "grok-4.7", label: "Grok 4.7" }, { id: "grok-4.5", label: "Grok 4.5" }] };
const ID = "a".repeat(48);
const KEY = "sk-ant-test-0123456789abcdefghij";
const accept = (r) => r.fulfill({ status: 202, json: { run_id: ID, cancel_token: "tok" } });
const forbid = (r) => r.fulfill({ status: 403, json: { error: "forbidden" } });

// api.post answers POST /api/runs; api.sent holds each request's body and the headers that matter.
async function open(page, { post = accept, hash = "#/new", tasks = TASKS, loopback = true } = {}) {
  const api = { post, csrf: "csrf-1", sent: [], errs: [] };
  page.on("pageerror", (e) => api.errs.push(String(e)));
  await page.route("**/api/session", (r) => r.fulfill({ json: { csrf: api.csrf, tasks, providers: ["anthropic", "openai"], capabilities: { loopback }, models: MODELS } }));
  await page.route("**/api/runs", (r) => {
    const h = r.request().headers();
    api.sent.push({ body: r.request().postDataJSON(), key: h["x-api-key"], csrf: h["x-csrf-token"] });
    return api.post(r);
  });
  await page.route("**/api/runs/*/events", (r) => r.fulfill({ contentType: "text/event-stream", body: 'id: 1\nevent: run_finished\ndata: {"solved": false, "attempts_used": 0, "stopped_reason": "cancelled"}\n\n' }));
  await page.goto(at(hash));
  await expect(page.locator("#newrun-form")).toBeVisible();
  return api;
}
const start = (page) => page.getByRole("button", { name: "Start run" });
const advanced = (page) => page.locator("#nr-advanced > summary");
const alert = (page) => page.locator("#newrun-form [role=alert]").filter({ visible: true });
const focused = (loc) => loc.evaluate((n) => n === document.activeElement);
async function tabTo(page, loc) {
  for (let i = 0; i < 40 && !(await focused(loc)); i++) await page.keyboard.press("Tab");
  await expect(loc).toBeFocused();
}
const noSideScroll = async (page) => expect(await page.evaluate(() => {
  const box = document.querySelector("#newrun");
  return Math.max(document.documentElement.scrollWidth - innerWidth, box.scrollWidth - box.clientWidth);
})).toBeLessThanOrEqual(0);

test("the basic form keeps the single HTTP LLM request as it was; Advanced is closed and prefilled", async ({ page }) => {
  const api = await open(page);
  await expect(page.locator("#nr-advanced")).not.toHaveAttribute("open");
  await expect(page.locator("#nr-trials")).toBeHidden();
  await expect(page.locator("#nr-trials")).toHaveValue("1");
  await expect(page.locator("#nr-agent")).toHaveValue("");
  await expect(page.locator("#nr-attempts")).toHaveValue("5");
  await expect(page.locator("#nr-plan")).toBeHidden();
  await page.locator("#nr-model-other").fill("claude-test-1");
  await page.locator("#nr-key").fill(KEY);
  await start(page).click();
  await expect(page).toHaveURL(/#\/run\/live$/);
  expect(api.sent).toEqual([{ body: { task_id: "cartpole_balance", provider: "anthropic", model: "claude-test-1", max_attempts: 5 }, key: KEY, csrf: "csrf-1" }]);
  expect(api.errs).toEqual([]);
});

test("several tasks and trials are sent as a tasks list, and the form says how many runs that is", async ({ page }) => {
  const api = await open(page);
  await page.locator("#nr-model-other").fill("m1");
  await page.locator("#nr-key").fill(KEY);
  await advanced(page).click();
  const more = page.getByRole("group", { name: "Also run these tasks" });
  await expect(more.getByRole("checkbox")).toHaveCount(2); // not the task chosen above
  await more.getByRole("checkbox", { name: "arm_reach" }).check();
  await more.getByRole("checkbox", { name: "block_push" }).check();
  await page.locator("#nr-task").selectOption("arm_reach"); // it is now the main task, so it must not be sent twice
  await expect(more.getByRole("checkbox", { name: "arm_reach" })).toHaveCount(0);
  await page.locator("#nr-trials").fill("3");
  await expect(page.locator("#nr-plan")).toHaveText("2 tasks, 3 trials each: 6 runs, up to 5 attempts each.");
  await start(page).click();
  await expect(page).toHaveURL(/#\/run\/live$/);
  expect(api.sent.map((s) => s.body)).toEqual([{ tasks: ["arm_reach", "block_push"], trials: 3, provider: "anthropic", model: "m1", max_attempts: 5 }]);
  await expect(page.locator("#runcard h1")).toHaveText("arm_reach and 1 more task");
  expect(api.errs).toEqual([]);
});

for (const agent of ["claude", "agy", "grok"]) {
  test(`${agent} needs no key: the key field is off and no key is sent`, async ({ page }) => {
    const api = await open(page);
    await page.locator("#nr-key").fill(KEY); // typed before the agent was changed
    await advanced(page).click();
    await page.locator("#nr-agent").selectOption(agent);
    await expect(page.locator("#nr-key")).toBeDisabled();
    await expect(page.locator("#nr-provider")).toBeDisabled();
    await expect(page.locator("#newrun-form")).toContainText(`Not needed: ${agent} uses its own login on this computer.`);
    await start(page).click();
    await expect(page).toHaveURL(/#\/run\/live$/);
    expect(api.sent).toEqual([{ body: { task_id: "cartpole_balance", agent, ...(agent === "grok" ? { model: "grok-4.7" } : {}), max_attempts: 5 }, key: undefined, csrf: "csrf-1" }]);
    await expect(page.locator("#runcard .line")).toContainText(agent);
    expect(api.errs).toEqual([]);
  });
}

test("going back from a CLI agent turns the key field on again; a model name is sent with a CLI agent", async ({ page }) => {
  const api = await open(page, { post: forbid });
  await advanced(page).click();
  await page.locator("#nr-agent").selectOption("claude");
  await page.locator("#nr-model").selectOption("opus");
  await start(page).click();
  await expect.poll(() => api.sent.length).toBe(1);
  expect(api.sent[0].body).toEqual({ task_id: "cartpole_balance", agent: "claude", model: "opus", max_attempts: 5 });
  await page.locator("#nr-agent").selectOption("");
  await expect(page.locator("#nr-key")).toBeEnabled();
  await expect(page.locator("#nr-provider")).toBeEnabled();
});

test("#/new?agent=claude&task= opens Advanced with that agent chosen", async ({ page }) => {
  await open(page, { hash: "#/new?agent=claude&task=block_push" });
  await expect(page.locator("#nr-advanced")).toHaveAttribute("open");
  await expect(page.locator("#nr-agent")).toHaveValue("claude");
  await expect(page.locator("#nr-task")).toHaveValue("block_push");
  await expect(page.locator("#nr-key")).toBeDisabled();
});

test("a server with one task shows the form without the list of more tasks", async ({ page }) => {
  const api = await open(page, { tasks: ["arm_reach"] });
  await advanced(page).click();
  await expect(page.locator("#nr-trials")).toBeVisible();
  await expect(page.getByRole("checkbox")).toHaveCount(0);
  expect(api.errs).toEqual([]);
});

test("the key is marked as required, unless a CLI agent does not need it", async ({ page }) => {
  await open(page);
  await expect(page.locator("#nr-key")).toHaveAttribute("required");
  await advanced(page).click();
  await page.locator("#nr-agent").selectOption("claude");
  await expect(page.locator("#nr-key")).not.toHaveAttribute("required");
});

test("a refused CLI run names the agent, not a provider", async ({ page }) => {
  await open(page, { post: (r) => r.fulfill({ status: 400, json: { error: "bad model" } }), hash: "#/new?agent=claude" });
  await start(page).click();
  await expect(alert(page)).toHaveText("The server refused the run (bad model). Check the task, agent and model, then try again.");
});

test("pressing Start twice sends one request", async ({ page }) => {
  let release;
  const held = new Promise((ok) => { release = ok; });
  const api = await open(page, { post: async (r) => { await held; await accept(r); }, hash: "#/new?agent=claude" });
  await start(page).focus();
  await page.keyboard.press("Enter");
  await page.keyboard.press("Enter");
  await expect(start(page)).toHaveAttribute("aria-disabled", "true");
  release();
  await expect(page).toHaveURL(/#\/run\/live$/);
  expect(api.sent.length).toBe(1);
});

test("a 403 says that the run needs the local server, keeps the form, and it can be sent again", async ({ page }) => {
  const api = await open(page, { post: forbid, loopback: false });
  await advanced(page).click();
  await page.locator("#nr-agent").selectOption("claude");
  await start(page).focus();
  await page.keyboard.press("Enter");
  await expect(alert(page)).toContainText("needs the local server on this computer");
  await expect(alert(page)).not.toContainText(/forbidden|403|refused the run/);
  await expect(page).toHaveURL(/#\/new$/);
  await expect(page.locator("#nr-agent")).toHaveValue("claude");
  await expect(start(page)).toBeFocused();
  api.post = accept;
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/#\/run\/live$/);
});

test("a 403 for a plain run with a key is not called loopback-only", async ({ page }) => {
  await open(page, { post: forbid });
  await page.locator("#nr-model-other").fill("m1");
  await page.locator("#nr-key").fill(KEY);
  await start(page).click();
  await expect(alert(page)).toContainText("The server refused the run");
});

test("a 403 from a restarted server (new CSRF token) is sent again with the new token, once", async ({ page }) => {
  const api = await open(page, { post: (r) => (r.request().headers()["x-csrf-token"] === "csrf-2" ? accept(r) : forbid(r)) });
  await advanced(page).click();
  await page.locator("#nr-agent").selectOption("claude");
  api.csrf = "csrf-2";
  await start(page).click();
  await expect(page).toHaveURL(/#\/run\/live$/);
  expect(api.sent.map((s) => s.csrf)).toEqual(["csrf-1", "csrf-2"]);
});

test("a server that does not answer is named, not a browser error text", async ({ page }) => {
  await open(page, { post: (r) => r.abort() });
  await page.locator("#nr-model-other").fill("m1");
  await page.locator("#nr-key").fill(KEY);
  await start(page).click();
  await expect(alert(page)).toHaveText("robocoder serve did not answer. Check that it is still running, then try again.");
});

for (const viewport of [{ width: 1440, height: 900 }, { width: 390, height: 844 }]) {
  test.describe(`${viewport.width}px`, () => {
    test.use({ viewport });

    test("the first bad field takes focus and the links of the error summary go to the bad fields (keyboard only)", async ({ page }) => {
      const api = await open(page);
      await advanced(page).click();
      await page.locator("#nr-trials").fill("9");
      await advanced(page).click(); // closed again: the bad field must still be reachable
      await page.locator("#nr-attempts").fill("");
      await page.locator("#nr-model-other").fill("m1");
      await page.locator("#nr-model-other").press("Enter");
      const box = page.locator(".wf-error-summary");
      await expect(page.locator("#nr-attempts")).toBeFocused();
      await expect(box.getByRole("link")).toHaveText(["Enter a number of attempts from 1 to 8.", "Enter your API key.", "Enter a number of trials from 1 to 8."]);
      await expect(page.locator("#nr-trials")).toHaveAttribute("aria-invalid", "true");
      await expect(page.locator("#nr-trials-error")).toBeVisible();
      await tabTo(page, box.getByRole("link", { name: "trials" }));
      await page.keyboard.press("Enter");
      await expect(page.locator("#nr-trials")).toBeFocused();
      await expect(page.locator("#nr-trials")).toBeInViewport();
      await noSideScroll(page);
      expect(api.sent).toEqual([]);

      await page.locator("#nr-trials").fill("2");
      await page.locator("#nr-attempts").fill("4");
      await page.locator("#nr-key").fill(KEY);
      await page.keyboard.press("Enter");
      await expect(page).toHaveURL(/#\/run\/live$/);
      expect(api.sent.map((s) => s.body)).toEqual([{ task_id: "cartpole_balance", trials: 2, provider: "anthropic", model: "m1", max_attempts: 4 }]);
    });

    test("a CLI run of two tasks starts with the keyboard only", async ({ page }) => {
      const api = await open(page);
      await tabTo(page, advanced(page));
      await page.keyboard.press("Enter");
      await tabTo(page, page.locator("#nr-agent"));
      await page.keyboard.press("a"); // Antigravity CLI
      await expect(page.locator("#nr-agent")).toHaveValue("agy");
      await tabTo(page, page.getByRole("checkbox", { name: "arm_reach" }));
      await page.keyboard.press("Space");
      await noSideScroll(page);
      for (const box of await page.locator("#nr-advanced label:visible").all()) expect((await box.boundingBox()).height).toBeGreaterThanOrEqual(24);
      await tabTo(page, start(page));
      await page.keyboard.press("Enter");
      await expect(page).toHaveURL(/#\/run\/live$/);
      expect(api.sent).toEqual([{ body: { tasks: ["cartpole_balance", "arm_reach"], agent: "agy", max_attempts: 5 }, key: undefined, csrf: "csrf-1" }]);
      expect(api.errs).toEqual([]);
    });
  });
}

test("the static server keeps the read-only text", async ({ page }) => {
  await page.goto(at("#/new"));
  await expect(page.locator("#newrun-static")).toContainText("Starting a run needs robocoder serve. This page is read-only.");
  await expect(page.locator("#nr-advanced")).toHaveCount(0);
});
