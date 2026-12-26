// Tasks list (#/tasks) and task builder (#/tasks/new), docs/WEB_FIRST.md W7c.
import { test, expect } from "@playwright/test";
import { execFileSync, spawn } from "node:child_process";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

const python = process.env.ROBOCODER_PYTHON || "python3";
const repo = resolve(import.meta.dirname, "..", "..");
const at = (hash) => `/web/index.html?data=${encodeURIComponent("/web/fixtures/workbench.json")}${hash}`;
const SESSION = { csrf: "tok", tasks: ["cartpole_balance", "arm_reach"], providers: ["anthropic", "openai"], capabilities: { loopback: true } };
const HASH = "ab12cd34ef56" + "0".repeat(52);
const ID = "custom_ab12cd34ef56";
const DRAFT = {
  valid: true, english: "Push the block to within 0.05 m of the point (0.1, 0.2) m on the table, within 10 seconds.",
  spec_hash: HASH, task_id: ID, spec: { rig: "block_push", goal: "push", target: [0.1, 0.2, 0], tolerance: 0.05, time_limit: 10 },
  source: "keywords", notes: ["target from the explicit point in the text"],
};
const TASKS = [
  { id: "cartpole_balance", goal: "Keep the pole up.", difficulty: "easy", rig: "cartpole_balance", builtin: true, source: "builtin", time_limit: 10 },
  { id: "arm_reach", goal: "Reach the point.", difficulty: "medium", rig: "arm_reach", builtin: true, source: "builtin", time_limit: 6 },
  { id: ID, goal: DRAFT.english, difficulty: "custom", rig: "block_push", builtin: false, source: "custom", time_limit: 10 },
];
const XSS = `<img src=x onerror="window.pwned=1"><b>bold</b>`;
test.use({ reducedMotion: "reduce", actionTimeout: 10000 });

function watch(page, allow) {
  const errs = [];
  page.on("console", (m) => { if (m.type() === "error" && !allow?.test(m.location()?.url || "")) errs.push(m.text()); });
  page.on("pageerror", (e) => errs.push(String(e)));
  return errs;
}
// A fake API on the static server. Tests replace `draft`, `approve`, `tasks` and `session`; `posts` holds the requests.
async function fakeApi(page, over = {}) {
  const api = { posts: [], session: SESSION, tasks: { json: { tasks: TASKS } }, draft: { json: DRAFT }, approve: { json: { task_id: ID, spec_hash: HASH } }, ...over };
  await page.route("**/api/session", (r) => r.fulfill({ json: api.session }));
  await page.route("**/api/tasks", (r) => r.fulfill(api.tasks));
  await page.route("**/api/menagerie", (r) => r.fulfill({ json: { robots: [] } }));
  for (const name of ["draft", "approve"]) {
    await page.route(`**/api/spec/${name}`, async (r) => {
      api.posts.push({ name, body: r.request().postDataJSON(), headers: r.request().headers() });
      const reply = typeof api[name] === "function" ? await api[name]() : api[name];
      return reply === "abort" ? r.abort() : r.fulfill(reply);
    });
  }
  return api;
}
const noSideScroll = async (page) => expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
const goal = (page) => page.getByLabel("Goal");
const button = (page, name) => page.getByRole("button", { name, exact: true });
const preview = (page) => page.locator("#task-preview");
const outcome = (page) => page.locator("#task-confirmed");
async function drafted(page, over) {
  const api = await fakeApi(page, over);
  await page.goto(at("#/tasks/new"));
  await goal(page).fill("push the block to (0.1, 0.2)");
  await button(page, "Draft task").click();
  await expect(preview(page).locator("h2")).toBeFocused();
  return api;
}

for (const viewport of [{ width: 1440, height: 900 }, { width: 390, height: 844 }]) {
  test.describe(`${viewport.width}px`, () => {
    test.use({ viewport });

    test("the list shows built-in and custom tasks, and offers a run only where the server can start one", async ({ page }) => {
      const errs = watch(page);
      await fakeApi(page);
      await page.goto(at("#/tasks"));
      await expect(page.locator("#app h1")).toHaveText("Tasks");
      await expect(page.locator("#app h1")).toBeFocused();
      await expect(page.getByRole("status")).toHaveText("2 built-in tasks, 1 custom task.");
      await expect(page.locator("#app h2")).toHaveText(["Built-in tasks", "Custom tasks"]);
      const rows = page.locator(".task-list > li");
      await expect(rows).toHaveCount(3);
      await expect(rows.nth(0)).toContainText("cartpole_balance");
      await expect(rows.nth(0)).toContainText("Keep the pole up.");
      await expect(rows.nth(0)).toContainText("easy");
      await expect(rows.nth(0).getByRole("link", { name: "Run cartpole_balance" })).toHaveAttribute("href", "#/new?task=cartpole_balance");
      await expect(rows.nth(2)).toContainText(DRAFT.english);
      await expect(rows.nth(2).getByRole("link")).toHaveCount(0); // #/new does not offer it, so it would select another task
      await expect(rows.nth(2)).toContainText(`robocoder run --agent claude --task ${ID}`);
      await expect(page.getByRole("link", { name: "Create a task" })).toHaveAttribute("href", "#/tasks/new");
      await noSideScroll(page);
      await rows.nth(1).getByRole("link").click();
      await expect(page.locator("#nr-task")).toHaveValue("arm_reach");
      expect(errs).toEqual([]);
    });

    test("static server: both pages are read-only text with a way on, and call nothing but the session", async ({ page }) => {
      const errs = watch(page, /\/api\/session$/);
      const calls = [];
      page.on("request", (r) => { if (/\/api\//.test(r.url())) calls.push(new URL(r.url()).pathname); });
      for (const [hash, name, h1] of [["#/tasks", "tasks", "Tasks"], ["#/tasks/new", "tasks-new", "New task"]]) {
        await page.goto("about:blank");
        await page.goto(at(hash));
        const section = page.locator(`[data-route="${name}"]`);
        await expect(section.locator(".wf-serve-note")).toContainText("robocoder serve");
        await expect(section).toContainText("read-only");
        await expect(section.locator("h1")).toHaveText(h1);
        await expect(section.locator("h1")).toBeFocused();
        await expect(section.locator("a.btn").first()).toBeInViewport({ ratio: 1 });
        await expect(section.locator("form, input, textarea, button")).toHaveCount(0);
        await noSideScroll(page);
      }
      expect(new Set(calls)).toEqual(new Set(["/api/session"]));
      expect(errs).toEqual([]);
    });

    test("keyboard only: goal, preview with hash, Confirm, then Run it opens the new run page with the task", async ({ page }) => {
      const errs = watch(page);
      const api = await fakeApi(page);
      await page.goto(at("#/tasks/new"));
      await expect(page.locator("#app h1")).toBeFocused();
      await page.keyboard.press("Tab");
      await expect(goal(page)).toBeFocused();
      await page.keyboard.type("push the block to (0.1, 0.2)");
      await page.keyboard.press("Tab");
      await expect(page.getByRole("radio", { name: "Choose for me" })).toBeFocused();
      await page.keyboard.press("Tab");
      await expect(page.getByLabel("Drafted by")).toBeFocused();
      await page.keyboard.press("Tab"); // no key or model field for keywords
      await expect(button(page, "Draft task")).toBeFocused();
      await page.keyboard.press("Enter");

      await expect(preview(page).locator("h2")).toBeFocused();
      await expect(preview(page)).toContainText("push the block to (0.1, 0.2)");
      await expect(preview(page)).toContainText(DRAFT.english);
      await expect(preview(page)).toContainText(DRAFT.notes[0]);
      await expect(preview(page)).toContainText(HASH);
      await expect(preview(page)).toContainText(ID);
      expect(api.posts).toHaveLength(1);
      expect(api.posts[0].body).toEqual({ goal: "push the block to (0.1, 0.2)" });
      expect(api.posts[0].headers["x-csrf-token"]).toBe("tok");
      expect(api.posts[0].headers).not.toHaveProperty("x-api-key");
      await noSideScroll(page);

      await expect(page.locator("#app")).not.toContainText("nothing is saved");
      api.session = { ...SESSION, tasks: [...SESSION.tasks, ID] }; // as the server answers once the task is saved
      await button(page, "Confirm").focus();
      await page.keyboard.press("Enter");
      await expect(outcome(page).locator("h2")).toBeFocused();
      expect(api.posts).toHaveLength(2);
      expect(api.posts[1].name).toBe("approve");
      expect(api.posts[1].body).toEqual({ spec: DRAFT.spec, confirmed_spec_hash: HASH });
      await expect(outcome(page).locator("h2")).toHaveText("Task saved");
      await expect(outcome(page)).toContainText(ID);
      const left = async (box) => Math.round((await box.boundingBox()).x);
      expect(await left(page.getByRole("link", { name: "Run it" }))).toBe(await left(button(page, "Confirm")));
      await noSideScroll(page);
      await page.keyboard.press("Tab");
      await expect(page.getByRole("link", { name: "Run it" })).toBeFocused();
      await page.keyboard.press("Enter");
      await expect(page).toHaveURL(new RegExp(`#/new\\?task=${ID}$`));
      await expect(page.locator("#nr-task")).toHaveValue(ID);
      expect(errs).toEqual([]);
    });

    test("saving is off under --allow-non-loopback: no Confirm, but the spec file and the command", async ({ page }) => {
      const errs = watch(page);
      const api = await drafted(page, { session: { ...SESSION, capabilities: { loopback: false } } });
      await expect(preview(page)).toContainText("Saving is off on this server");
      await expect(preview(page)).toContainText("--allow-non-loopback");
      await expect(button(page, "Confirm")).toHaveCount(0);
      await expect(page.locator("#app")).not.toContainText("Confirm");
      await expect(preview(page)).toContainText("robocoder run --agent claude --spec spec_ab12cd34ef56.json");
      const wait = page.waitForEvent("download");
      await button(page, "Download spec").click();
      const file = await wait;
      expect(file.suggestedFilename()).toBe("spec_ab12cd34ef56.json");
      expect(JSON.parse(readFileSync(await file.path(), "utf8"))).toEqual(DRAFT.spec);
      expect(api.posts.map((p) => p.name)).toEqual(["draft"]);
      await noSideScroll(page);
      expect(errs).toEqual([]);
    });
  });
}

test("no custom tasks: the list says so. A list that does not load says what to do", async ({ page }) => {
  const api = await fakeApi(page, { tasks: { json: { tasks: TASKS.slice(0, 2) } } });
  await page.goto(at("#/tasks"));
  await expect(page.getByRole("status")).toHaveText("2 built-in tasks, no custom tasks.");
  await expect(page.locator("#app h2")).toHaveText(["Built-in tasks"]);
  for (const reply of [{ status: 500, body: "" }, { json: { tasks: "x" } }]) {
    api.tasks = reply;
    await page.reload();
    await expect(page.getByRole("status")).toHaveText("The task list could not be loaded.");
    await expect(page.locator('[data-route="tasks"]')).toContainText("reload the page");
  }
});

test("server strings are text, never markup", async ({ page }) => {
  await fakeApi(page, { tasks: { json: { tasks: [{ ...TASKS[0], goal: XSS, difficulty: XSS }, { ...TASKS[2], id: XSS, goal: XSS }] } } });
  await page.goto(at("#/tasks"));
  await expect(page.locator(".task-list").first()).toContainText(XSS);
  await page.unrouteAll();
  const evil = { ...DRAFT, english: XSS, notes: [XSS], spec_hash: XSS, task_id: XSS, spec: { rig: XSS } };
  await page.goto("about:blank");
  await drafted(page, { draft: { json: evil }, approve: { json: evil } });
  await expect(preview(page)).toContainText(XSS);
  await button(page, "Confirm").click();
  await expect(outcome(page)).toContainText(XSS);
  await expect(page.getByRole("link", { name: "Run it" })).toHaveAttribute("href", `#/new?task=${encodeURIComponent(XSS)}`);
  expect(await page.locator("#app b, #app img[src=x]").count()).toBe(0);
  expect(await page.evaluate(() => window.pwned)).toBeUndefined();
});

test("an empty goal is a field error and sends nothing; a refused goal shows the reason and keeps the text", async ({ page }) => {
  const api = await fakeApi(page, { draft: { status: 400, json: { error: "arm_reach has nothing to push; use the block_push rig" } } });
  await page.goto(at("#/tasks/new"));
  await goal(page).fill("   ");
  await button(page, "Draft task").click();
  const alert = page.getByRole("alert");
  await expect(alert).toBeFocused();
  await expect(alert).toContainText("Enter a goal");
  await expect(goal(page)).toHaveAttribute("aria-invalid", "true");
  expect(api.posts).toEqual([]);
  await goal(page).fill("push the block left");
  await page.getByRole("radio", { name: "arm_reach" }).check();
  await button(page, "Draft task").click();
  await expect(alert).toContainText("arm_reach has nothing to push; use the block_push rig");
  await expect(alert).toBeFocused();
  await expect(goal(page)).toHaveValue("push the block left");
  await expect(goal(page)).not.toHaveAttribute("aria-invalid", "true");
  await expect(preview(page)).toBeHidden();
  expect(api.posts[0].body).toEqual({ goal: "push the block left", rig: "arm_reach" });
  api.draft = "abort";
  await button(page, "Draft task").click();
  await expect(alert).toContainText("robocoder serve did not answer");
});

test("a model drafts only with a key, which goes in the header and nowhere else", async ({ page }) => {
  const key = "sk-ant-test-0123456789abcdefghij";
  const api = await fakeApi(page);
  await page.goto(at("#/tasks/new"));
  await goal(page).fill("push the block");
  await expect(page.getByLabel("API key")).toBeHidden();
  await page.getByLabel("Drafted by").selectOption("anthropic");
  await button(page, "Draft task").click();
  await expect(page.getByRole("alert")).toContainText("Enter an API key");
  expect(api.posts).toEqual([]);
  await page.getByLabel("API key").fill(`${key}\u200b`); // copied with an invisible character: fetch() cannot send it
  await button(page, "Draft task").click();
  await expect(page.getByRole("alert")).toContainText("Copy the API key again");
  expect(api.posts).toEqual([]);
  await page.getByLabel("API key").fill(key);
  await page.getByLabel("Model").fill("claude-test-1");
  await button(page, "Draft task").click();
  await expect(preview(page).locator("h2")).toBeFocused();
  expect(api.posts[0].headers["x-api-key"]).toBe(key);
  expect(api.posts[0].body).toEqual({ goal: "push the block", drafter: "anthropic", model: "claude-test-1" });
  // Changing the provider empties the key: it belongs to the other one.
  await page.getByLabel("Drafted by").selectOption("openai");
  await expect(page.getByLabel("API key")).toHaveValue("");
  await page.getByLabel("Drafted by").selectOption({ label: "Keywords (no API key)" });
  await button(page, "Draft task").click();
  await expect.poll(() => api.posts.length).toBe(2);
  expect(api.posts[1].headers).not.toHaveProperty("x-api-key");
  expect(api.posts[1].body).toEqual({ goal: "push the block" });
  expect(await page.evaluate(() => JSON.stringify([{ ...localStorage }, { ...sessionStorage }, location.href]))).not.toContain(key);
});

test("one request at a time, and a new draft takes the old preview and confirmation away", async ({ page }) => {
  const api = await drafted(page);
  await button(page, "Confirm").click();
  await expect(outcome(page)).toBeVisible();
  let release;
  const held = new Promise((r) => { release = r; });
  api.draft = async () => { await held; return { json: { ...DRAFT, english: "Second draft." } }; };
  const draft = button(page, "Draft task");
  await draft.focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("status")).toContainText("Drafting");
  await expect(preview(page)).toBeHidden();
  await expect(outcome(page)).toBeHidden();
  await expect(draft).toBeFocused();
  await page.keyboard.press("Enter");
  await goal(page).fill("something else"); // typed while the server works: the preview still names the goal it is for
  release();
  await expect(preview(page)).toContainText("Second draft.");
  await expect(preview(page)).toContainText("push the block to (0.1, 0.2)");
  expect(api.posts.map((p) => p.name)).toEqual(["draft", "approve", "draft"]);
});

test("Confirm shows why the server did not save the task, and can be pressed again", async ({ page }) => {
  const api = await drafted(page, { approve: { status: 409, json: { error: "this spec does not have the confirmed hash. Draft the task again." } } });
  await button(page, "Confirm").click();
  await expect(page.getByRole("alert")).toContainText("Draft the task again");
  for (const [reply, text] of [[{ json: {} }, "The server answered 200."], [{ status: 500, body: "" }, "The server answered 500."], ["abort", "robocoder serve did not answer"]]) {
    api.approve = reply;
    await button(page, "Confirm").click();
    await expect(page.getByRole("alert")).toContainText(text);
    await expect(outcome(page)).toBeHidden();
  }
  await expect(preview(page)).toBeVisible();
  api.approve = { json: { task_id: ID, spec_hash: HASH } };
  await button(page, "Confirm").click();
  await expect(outcome(page).locator("h2")).toHaveText("Task saved");
  await expect(page.getByRole("alert")).toBeHidden();
});

test("leaving while the draft is on its way leaves the other page alone", async ({ page }) => {
  let release;
  const held = new Promise((r) => { release = r; });
  const errs = watch(page);
  await fakeApi(page, { draft: async () => { await held; return { json: DRAFT }; } });
  await page.goto(at("#/tasks/new"));
  await goal(page).fill("push the block");
  const asked = page.waitForRequest("**/api/spec/draft");
  await button(page, "Draft task").click();
  await asked;
  await page.locator("#nav-tasks").click();
  await expect(page.locator("#app h1")).toHaveText("Tasks");
  const answered = page.waitForResponse("**/api/spec/draft");
  release();
  await answered;
  await expect(page.locator(".task-list > li")).toHaveCount(3);
  await expect(page.locator("#app h1")).toBeFocused();
  expect(errs).toEqual([]);
});

test.describe("robocoder serve", () => {
  // Its own root: Confirm writes to results/custom_specs, which must not be the repo's.
  const script = `
import sys, tempfile
from pathlib import Path
from robocoder.serve import make_server
with tempfile.TemporaryDirectory() as d:
    (Path(d) / "web").symlink_to(Path("web").resolve())
    s = make_server(root=Path(d), port=0)
    print(f"http://127.0.0.1:{s.server_address[1]}", flush=True)
    s.serve_forever(poll_interval=0.05)
`;
  let proc, origin;
  test.beforeAll(async () => {
    proc = spawn(python, ["-c", script], { cwd: repo, env: { ...process.env, PYTHONPATH: repo }, stdio: ["ignore", "pipe", "pipe"] });
    origin = await new Promise((ok, fail) => {
      let out = "";
      const timer = setTimeout(() => { proc.kill(); fail(new Error("serve did not start: " + out)); }, 30000);
      proc.on("exit", (c) => { clearTimeout(timer); fail(new Error(`serve exited ${c}: ${out}`)); });
      for (const s of [proc.stdout, proc.stderr]) s.on("data", (d) => { out += d; const m = out.match(/http:\/\/127\.0\.0\.1:\d+/); if (m) { clearTimeout(timer); ok(m[0]); } });
    });
  });
  test.afterAll(() => proc?.kill());

  test("the real server saves a confirmed task, and Run it opens the new run page with it; the CLI reads the downloaded spec with the same hash", async ({ page }, info) => {
    test.setTimeout(90000);
    const errs = watch(page);
    await page.goto(origin + at("#/tasks"));
    const { tasks } = await page.evaluate(async () => (await fetch("/api/tasks")).json());
    expect(tasks.length).toBeGreaterThan(10);
    await expect(page.locator(".task-list .job-task")).toHaveText(tasks.map((t) => t.id));
    await page.getByRole("link", { name: "Create a task" }).click();
    await goal(page).fill("push the block to (0.1, 0.2) within 4 cm in 8 seconds");
    await button(page, "Draft task").click();
    await expect(preview(page)).toContainText("within 0.04 m of the point (0.1, 0.2) m on the table, within 8 seconds", { timeout: 45000 });
    const hash = (await preview(page).textContent()).match(/[0-9a-f]{64}/)[0];
    await button(page, "Confirm").click();
    const id = `custom_${hash.slice(0, 12)}`;
    await expect(outcome(page).locator("h2")).toHaveText("Task saved", { timeout: 45000 });
    await expect(outcome(page)).toContainText(id);
    const wait = page.waitForEvent("download");
    await button(page, "Download spec").click();
    const file = info.outputPath("spec.json");
    await (await wait).saveAs(file);
    const out = execFileSync(python, ["-m", "robocoder.cli", "spec", "check", file], { cwd: repo, env: { ...process.env, PYTHONPATH: repo }, encoding: "utf8" });
    expect(out).toContain(hash);
    await page.getByRole("link", { name: "Run it" }).click();
    await expect(page).toHaveURL(new RegExp(`#/new\\?task=${id}$`));
    await expect(page.locator("#nr-task")).toHaveValue(id);
    const status = await page.evaluate(async (task) => {
      const { csrf } = await (await fetch("/api/session")).json();
      return (await fetch("/api/runs", { method: "POST", headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf }, body: JSON.stringify({ task_id: task, agent: "scripted" }) })).status;
    }, id);
    expect(status).toBe(202);
    await page.locator("#nav-tasks").click();
    await expect(page.locator(".task-list").last()).toContainText(id);
    await expect(page.getByRole("link", { name: `Run ${id}` })).toHaveAttribute("href", `#/new?task=${id}`);
    expect(errs).toEqual([]);
  });
});
