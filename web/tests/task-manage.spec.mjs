// Rename and delete saved custom tasks on #/tasks (POST /api/tasks/rename and /api/tasks/delete), and the names on #/new.
import { test, expect } from "@playwright/test";
import { spawn } from "node:child_process";
import { resolve } from "node:path";

const python = process.env.ROBOCODER_PYTHON || "python3";
const repo = resolve(import.meta.dirname, "..", "..");
const at = (hash) => `/web/index.html?data=${encodeURIComponent("/web/fixtures/workbench.json")}${hash}`;
const A = "custom_ab12cd34ef56", B = "custom_0123456789ab";
const XSS = `<img src=x onerror="window.pwned=1"><b>bold</b>`;
const custom = (id, goal, name = null) => ({ id, name, goal, difficulty: "custom", rig: "block_push", builtin: false, source: "custom", time_limit: 10 });
const BUILTIN = { id: "cartpole_balance", goal: "Keep the pole up.", difficulty: "easy", rig: "cartpole_balance", builtin: true, source: "builtin", time_limit: 10 };
test.use({ reducedMotion: "reduce", actionTimeout: 10000 });

// A fake API that keeps the tasks as the server does. `reply` answers the next rename or delete instead of it.
async function fakeApi(page, { rows = [custom(A, "Push the block."), custom(B, "Reach the point.", "Reach")], loopback = true } = {}) {
  const api = { rows, posts: [], reply: null };
  await page.route("**/api/session", (r) => r.fulfill({ json: {
    csrf: "tok", tasks: ["cartpole_balance", ...api.rows.map((t) => t.id)], providers: ["anthropic"], capabilities: { loopback },
    task_names: Object.fromEntries(api.rows.filter((t) => t.name).map((t) => [t.id, t.name])),
  } }));
  await page.route("**/api/tasks", (r) => r.fulfill({ json: { tasks: [BUILTIN, ...api.rows] } }));
  for (const op of ["rename", "delete"]) {
    await page.route(`**/api/tasks/${op}`, async (r) => {
      const body = r.request().postDataJSON();
      api.posts.push({ op, body, csrf: r.request().headers()["x-csrf-token"] });
      const reply = await api.reply?.();
      if (reply) return reply === "abort" ? r.abort() : r.fulfill(reply);
      if (op === "delete") api.rows = api.rows.filter((t) => t.id !== body.task_id);
      else api.rows = api.rows.map((t) => (t.id === body.task_id ? { ...t, name: body.name.trim() || null } : t));
      return r.fulfill({ json: { task_id: body.task_id, ...(op === "rename" && { name: body.name.trim() || null }) } });
    });
  }
  return api;
}
const button = (page, name) => page.getByRole("button", { name, exact: true });
const dialog = (page) => page.getByRole("dialog");
const row = (page, id) => page.locator(".task-list > li", { hasText: id });
const status = (page) => page.locator('[data-route="tasks"]').getByRole("status");
const fits = async (page) => {
  expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
  const box = await dialog(page).boundingBox(), { width, height } = page.viewportSize();
  expect(box.x).toBeGreaterThanOrEqual(0);
  expect(box.y).toBeGreaterThanOrEqual(0);
  expect(box.x + box.width).toBeLessThanOrEqual(width);
  expect(box.y + box.height).toBeLessThanOrEqual(height);
  for (const b of await dialog(page).getByRole("button").all()) expect((await b.boundingBox()).height).toBeGreaterThanOrEqual(44);
};

for (const viewport of [{ width: 1440, height: 900 }, { width: 390, height: 844 }]) {
  test.describe(`${viewport.width}px`, () => {
    test.use({ viewport });

    test("keyboard only: rename a task, then take the name away", async ({ page }) => {
      const api = await fakeApi(page);
      await page.goto(at("#/tasks"));
      await expect(row(page, B).locator(".task-name")).toHaveText("Reach");
      await expect(row(page, A).locator(".task-name")).toHaveCount(0);
      await button(page, `Rename ${A}`).focus();
      await page.keyboard.press("Enter");
      await expect(dialog(page)).toHaveAccessibleName(`Rename ${A}`);
      const field = page.getByLabel("Name", { exact: true });
      await expect(field).toBeFocused();
      await expect(field).toHaveValue("");
      await expect(field).toHaveAccessibleDescription(/60 characters.*empty/i);
      await fits(page);
      await page.keyboard.type("Push left");
      await page.keyboard.press("Enter");
      await expect(dialog(page)).toHaveCount(0);
      await expect(row(page, A).locator(".task-name")).toHaveText("Push left");
      await expect(row(page, A).locator(".job-task")).toHaveText(A); // the id does not change
      await expect(status(page)).toHaveText(`Renamed ${A} to Push left. 1 built-in task, 2 custom tasks.`);
      const again = button(page, `Rename Push left (${A})`);
      await expect(again).toBeFocused();
      expect(api.posts).toEqual([{ op: "rename", body: { task_id: A, name: "Push left" }, csrf: "tok" }]);

      await page.keyboard.press("Enter");
      await expect(field).toHaveValue("Push left");
      await page.keyboard.press("ControlOrMeta+a");
      await page.keyboard.press("Delete");
      await page.keyboard.press("Enter");
      await expect(row(page, A).locator(".task-name")).toHaveCount(0);
      await expect(status(page)).toContainText(`Removed the name of ${A}.`);
      await expect(button(page, `Rename ${A}`)).toBeFocused();
    });

    test("keyboard only: delete asks first, Cancel and Escape keep the task, Delete removes it", async ({ page }) => {
      const api = await fakeApi(page);
      await page.goto(at("#/tasks"));
      const opener = button(page, `Delete Reach (${B})`);
      await opener.focus();
      await page.keyboard.press("Enter");
      await expect(dialog(page)).toHaveAccessibleName("Delete this task?");
      await expect(dialog(page)).toHaveAccessibleDescription(new RegExp(`Reach \\(${B}\\).*Reach the point\\..*replayed`));
      await expect(button(page, "Cancel")).toBeFocused(); // a second Enter does not delete
      await fits(page);
      await page.keyboard.press("Enter");
      await expect(dialog(page)).toHaveCount(0);
      await expect(opener).toBeFocused();
      await page.keyboard.press("Enter");
      await expect(dialog(page)).toBeVisible();
      await page.keyboard.press("Escape");
      await expect(dialog(page)).toHaveCount(0);
      await expect(opener).toBeFocused();
      expect(api.posts).toEqual([]);

      await page.keyboard.press("Enter");
      await page.keyboard.press("Shift+Tab");
      await expect(button(page, "Delete task")).toBeFocused();
      await page.keyboard.press("Enter");
      await expect(row(page, B)).toHaveCount(0);
      await expect(row(page, A)).toHaveCount(1);
      await expect(status(page)).toHaveText(`Deleted Reach (${B}). 1 built-in task, 1 custom task.`);
      await expect(page.locator("#app h2", { hasText: "Custom tasks" })).toBeFocused();
      expect(api.posts).toEqual([{ op: "delete", body: { task_id: B }, csrf: "tok" }]);

      await button(page, `Delete ${A}`).click(); // the last one: its heading goes too
      await button(page, "Delete task").click();
      await expect(status(page)).toHaveText(`Deleted ${A}. 1 built-in task, no custom tasks.`);
      await expect(page.locator("#app h1")).toBeFocused();
    });
  });
}

test("a refusal stays in the dialog, keeps the text and can be tried again; the list is as before", async ({ page }) => {
  const api = await fakeApi(page);
  await page.goto(at("#/tasks"));
  await button(page, `Rename ${A}`).click();
  const field = page.getByLabel("Name", { exact: true });
  await field.fill("a\u202eb");
  for (const [reply, text] of [[{ status: 400, json: { error: "a name has at most 60 characters" } }, "a name has at most 60 characters"],
    [{ status: 500, body: "" }, "The server answered 500."], ["abort", "robocoder serve did not answer"]]) {
    api.reply = () => reply;
    await button(page, "Save name").click();
    await expect(dialog(page).getByRole("alert")).toContainText(text);
    await expect(field).toHaveValue("a\u202eb");
  }
  await button(page, "Cancel").click();
  await expect(row(page, A).locator(".task-name")).toHaveCount(0);
  api.reply = () => ({ status: 404, json: { error: "no saved custom task has this id" } });
  await button(page, `Delete ${A}`).click();
  await button(page, "Delete task").click();
  await expect(dialog(page).getByRole("alert")).toContainText("no saved custom task has this id");
  api.reply = null;
  await button(page, "Delete task").click();
  await expect(row(page, A)).toHaveCount(0);
});

test("one request at a time; closing the dialog or leaving the page meanwhile is safe", async ({ page }) => {
  const errs = [];
  page.on("pageerror", (e) => errs.push(String(e)));
  const api = await fakeApi(page);
  let release;
  const hold = () => { const held = new Promise((r) => { release = r; }); api.reply = async () => { await held; }; };
  await page.goto(at("#/tasks"));
  hold();
  await button(page, `Delete ${A}`).click();
  await button(page, "Delete task").click();
  await button(page, "Delete task").click();
  await expect.poll(() => api.posts.length).toBe(1);
  await button(page, "Cancel").click(); // too late to stop it: the list still says what happened
  release();
  await expect(row(page, A)).toHaveCount(0);
  await expect(status(page)).toContainText(`Deleted ${A}.`);
  expect(api.posts).toHaveLength(1);

  hold();
  await button(page, `Delete Reach (${B})`).click();
  await button(page, "Delete task").click();
  await expect.poll(() => api.posts.length).toBe(2);
  await page.evaluate(() => { location.hash = "#/new"; });
  await expect(page.locator("#nr-task")).toBeVisible();
  const answered = page.waitForResponse("**/api/tasks/delete");
  release();
  await answered;
  await expect(dialog(page)).toHaveCount(0);
  await expect(page.locator("#nr-task")).toBeVisible();
  expect(errs).toEqual([]);
});

test("a task deleted elsewhere leaves the list when its dialog closes", async ({ page }) => {
  const api = await fakeApi(page);
  await page.goto(at("#/tasks"));
  await button(page, `Delete ${A}`).click();
  api.rows = api.rows.filter((t) => t.id !== A);
  api.reply = () => ({ status: 404, json: { error: "no saved custom task has this id" } });
  await button(page, "Delete task").click();
  await expect(dialog(page).getByRole("alert")).toContainText("no saved custom task has this id");
  await button(page, "Cancel").click();
  await expect(row(page, A)).toHaveCount(0);
  await expect(status(page)).toHaveText("1 built-in task, 1 custom task.");
  await expect(page.locator("#app h2", { hasText: "Custom tasks" })).toBeFocused();
});

test("an older answer for the list does not replace a newer one, and a list that fails twice says so once", async ({ page }) => {
  const api = await fakeApi(page);
  await page.goto(at("#/tasks"));
  await expect(row(page, A)).toHaveCount(1);
  let release, calls = 0;
  const held = new Promise((r) => { release = r; });
  await page.route("**/api/tasks", async (r) => {
    const tasks = [BUILTIN, ...api.rows];
    if (++calls === 1) await held;
    await r.fulfill({ json: { tasks } });
  });
  await button(page, `Delete ${A}`).click();
  await button(page, "Delete task").click();
  await expect.poll(() => calls).toBe(1); // still loading the list without A
  await button(page, `Delete Reach (${B})`).click();
  await button(page, "Delete task").click();
  await expect(status(page)).toContainText("no custom tasks");
  const old = page.waitForResponse("**/api/tasks");
  release();
  await (await old).finished();
  await page.evaluate(() => new Promise((r) => { setTimeout(r, 100); }));
  await expect(row(page, B)).toHaveCount(0);
  await expect(status(page)).toHaveText(`Deleted Reach (${B}). 1 built-in task, no custom tasks.`);

  api.rows = [custom(A, "Push the block."), custom(B, "Reach the point.")];
  await page.reload();
  let failed = 0, open;
  const gate = new Promise((r) => { open = r; });
  await expect(row(page, A)).toHaveCount(1);
  await page.route("**/api/tasks", async (r) => { failed++; await gate; await r.fulfill({ status: 500, body: "" }); });
  for (const id of [A, B]) {
    await button(page, `Delete ${id}`).click();
    await button(page, "Delete task").click();
    await expect(dialog(page)).toHaveCount(0);
  }
  await expect.poll(() => failed).toBe(2);
  open();
  await expect(status(page)).toContainText("could not be loaded");
  await expect(page.getByText("is still running, then reload the page")).toHaveCount(1);
});

test("no rename or delete for built-in tasks, nor under --allow-non-loopback", async ({ page }) => {
  await fakeApi(page);
  await page.goto(at("#/tasks"));
  await expect(row(page, A).getByRole("button")).toHaveText(["Rename", "Delete"]);
  await expect(row(page, "cartpole_balance").getByRole("button")).toHaveCount(0);
  await page.unrouteAll();
  await fakeApi(page, { loopback: false });
  await page.reload();
  await expect(row(page, B)).toContainText("Reach");
  await expect(page.locator(".task-list").getByRole("button")).toHaveCount(0);
});

test("a name is text, never markup, in the list, the dialogs and the new run form, which keeps sending the id", async ({ page }) => {
  await fakeApi(page, { rows: [custom(A, "Push the block.", XSS), custom(B, "Reach the point.")] });
  await page.goto(at("#/tasks"));
  await expect(row(page, A).locator(".task-name")).toHaveText(XSS);
  await button(page, `Delete ${XSS} (${A})`).click();
  await expect(dialog(page)).toContainText(XSS);
  await page.keyboard.press("Escape");
  await button(page, `Rename ${XSS} (${A})`).click();
  await expect(page.getByLabel("Name", { exact: true })).toHaveValue(XSS);
  await page.keyboard.press("Escape");
  await page.getByRole("link", { name: `Run ${XSS} (${A})` }).click();
  await expect(page.locator("#nr-task")).toHaveValue(A);
  await expect(page.locator("#nr-task option:checked")).toHaveText(`${XSS} (${A})`);
  await expect(page.locator("#nr-task option")).toHaveText(["cartpole_balance", `${XSS} (${A})`, B]);
  await page.locator("#nr-advanced > summary").click();
  await page.locator("#nr-task").selectOption("cartpole_balance");
  await expect(page.getByRole("checkbox", { name: `${XSS} (${A})` })).toHaveValue(A);
  expect(await page.locator("#app b, #app img[src=x]").count()).toBe(0);
  expect(await page.evaluate(() => window.pwned)).toBeUndefined();
});

test.describe("robocoder serve", () => {
  const script = `
import json, sys, tempfile
from pathlib import Path
from robocoder.customtasks import register_spec
from robocoder.serve import make_server
from robocoder.spec import CustomTaskSpec
with tempfile.TemporaryDirectory() as d:
    (Path(d) / "web").symlink_to(Path("web").resolve())
    spec = {"rig": "block_push", "goal": "push", "target": [0.1, 0.2, 0], "tolerance": 0.05, "time_limit": 10}
    register_spec(CustomTaskSpec.from_json(json.dumps(spec)), Path(d).resolve() / "results" / "custom_specs")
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

  test("the real server renames and deletes, also after a reload", async ({ page }) => {
    await page.goto(origin + at("#/tasks"));
    await page.getByRole("button", { name: /^Rename custom_/ }).click();
    await page.getByLabel("Name", { exact: true }).fill("Push to the right");
    await button(page, "Save name").click();
    await expect(page.locator(".task-name")).toHaveText("Push to the right");
    await page.reload();
    await expect(page.locator(".task-name")).toHaveText("Push to the right");
    await page.getByRole("button", { name: /^Delete Push to the right/ }).click();
    await button(page, "Delete task").click();
    await expect(status(page)).toContainText("no custom tasks");
    await page.reload();
    await expect(status(page)).toContainText("no custom tasks");
  });
});
