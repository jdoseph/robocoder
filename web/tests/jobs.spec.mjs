// Jobs list page (#/jobs, docs/WEB_FIRST.md W5a): GET /api/runs, with expired jobs left out.
import { test, expect } from "@playwright/test";
import { spawn } from "node:child_process";
import { resolve } from "node:path";

const python = process.env.ROBOCODER_PYTHON || "python3";
const repo = resolve(import.meta.dirname, "..", "..");
const PAGE = `/web/index.html?data=${encodeURIComponent("/web/fixtures/workbench.json")}#/jobs`;
const SESSION = { csrf: "tok", tasks: ["cartpole_balance"], providers: ["anthropic"] };
const id = (c) => c.repeat(48);
const job = (c, over) => ({
  run_id: id(c), kind: "run", status: "finished", position: null, task: "cartpole_balance", provider: "anthropic", model: `model-${c}`,
  max_attempts: 3, error: null, summary: null, events: 1, last_event_id: 1, ...over,
});
const JOBS = [
  job("a", { status: "queued", position: 2 }),
  job("b", { status: "queued", position: 1, task: "arm_reach" }),
  job("c", { status: "running" }),
  job("d", { summary: { solved: true, attempts_used: 2, stopped_reason: "solved" } }),
  job("e", { summary: { solved: false, attempts_used: 3, stopped_reason: "max_attempts" } }),
  job("f", { status: "cancelled", summary: { solved: false, attempts_used: 0, stopped_reason: "cancelled" } }),
  job("9", { status: "error", error: "ValueError" }),
];

function watch(page, allow = /\/api\/session$/) {
  const errs = [];
  page.on("console", (m) => { if (m.type() === "error" && !allow?.test(m.location()?.url || "")) errs.push(m.text()); });
  page.on("pageerror", (e) => errs.push(String(e)));
  return errs;
}
// A fake API on the static server. `state.list()` answers GET /api/runs, `state.alive` the snapshots.
async function fakeApi(page, rows) {
  const state = { calls: [], list: () => ({ json: { runs: rows } }) };
  await page.route("**/api/session", (r) => r.fulfill({ json: SESSION }));
  await page.route("**/api/runs", (r) => { state.calls.push("list"); return r.fulfill(state.list()); });
  await page.route("**/api/runs/*", (r) => {
    state.calls.push(r.request().url().split("/").pop());
    return r.fulfill({ json: rows[0] });
  });
  return state;
}
const items = (page) => page.locator("#jobs-list > li");
const noSideScroll = async (page) => expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);

for (const viewport of [{ width: 1440, height: 900 }, { width: 390, height: 844 }]) {
  test.describe(`${viewport.width}px`, () => {
    test.use({ viewport });

    test("lists queued, running and finished jobs in the server's order, each with its status in words", async ({ page }) => {
      const errs = watch(page, null);
      await fakeApi(page, JOBS);
      await page.goto(PAGE);
      await expect(items(page)).toHaveCount(7);
      await expect(page.locator("#app h1")).toHaveText("Jobs");
      await expect(page.locator("#app h1")).toBeFocused();
      await expect(page.locator("#jobs-list .job-status")).toHaveText([
        "Queued, position 2", "Queued, position 1", "Running", "Finished, solved", "Finished, not solved", "Cancelled", "Error: ValueError"]);
      await expect(page.locator("#jobs-list .job-task")).toHaveText(["cartpole_balance", "arm_reach", ...Array(5).fill("cartpole_balance")]);
      await expect(items(page).nth(0)).toContainText("anthropic, model-a, up to 3 attempts");
      await expect(items(page).nth(3)).toContainText("anthropic, model-d, 2 of 3 attempts");
      await expect(items(page).nth(3).getByRole("link")).toHaveAttribute("href", `#/job/${id("d")}`);
      await expect(page.getByRole("status")).toContainText("7 jobs");
      await noSideScroll(page);
      expect(errs).toEqual([]);
    });

    test("a job with room for one attempt says attempt, not attempts (#102)", async ({ page }) => {
      await fakeApi(page, [job("a", { status: "queued", position: 1, max_attempts: 1 }), job("b", { max_attempts: 1, summary: { solved: true, attempts_used: 1, stopped_reason: "solved" } })]);
      await page.goto(PAGE);
      await expect(items(page).nth(0).locator(".job-sub")).toHaveText(/, up to 1 attempt$/);
      await expect(items(page).nth(1).locator(".job-sub")).toHaveText(/, 1 of 1 attempt$/);
    });

    test("a finished job of several trials says how many were solved when only some were", async ({ page }) => {
      const errs = watch(page, null);
      const row = (solved, trial) => ({ task: "cartpole_balance", trial, solved, attempts_used: 1, stopped_reason: solved ? null : "max_attempts" });
      const many = (results, solved = false) => ({ trials: 4, summary: { solved, attempts_used: 4, stopped_reason: "max_attempts", results } });
      const cases = [
        [many([true, false, true, true].map(row)), "Finished, 3 of 4 solved", "part"],
        [many([true, true, true, true].map(row), true), "Finished, solved", "ok"],
        [many([false, false, false, false].map(row)), "Finished, not solved", "error"],
        // a job that did not finish keeps its own words and color
        [{ ...many([true, false].map(row)), status: "cancelled" }, "Cancelled", "cancelled"],
        [{ ...many([true, false].map(row)), status: "error", error: "ValueError" }, "Error: ValueError", "error"],
        // no list to count from: as before
        [many(undefined), "Finished, not solved", "error"],
        [many(null), "Finished, not solved", "error"],
        [many("3 of 4"), "Finished, not solved", "error"],
        [many([]), "Finished, not solved", "error"],
        [many([null, row(true, 1), 7]), "Finished, not solved", "error"],
        [many([row(true, 0), { solved: "<img src=x>" }]), "Finished, not solved", "error"],
      ];
      await fakeApi(page, cases.map(([over], i) => job(i.toString(16), over)));
      await page.goto(PAGE);
      const texts = page.locator("#jobs-list .job-status");
      await expect(texts).toHaveText(cases.map(([, text]) => text));
      expect(await texts.evaluateAll((ns) => ns.map((n) => n.dataset.look))).toEqual(cases.map(([, , look]) => look));
      await expect(items(page).first().getByRole("link")).toHaveAccessibleName(/^cartpole_balance Finished, 3 of 4 solved anthropic/);
      await noSideScroll(page);
      expect(errs).toEqual([]);
    });

    test("a long list and long names stay on the page, and the last job can be reached", async ({ page }) => {
      const rows = Array.from({ length: 40 }, (_, i) => job("d", { run_id: String(i).padStart(48, "0"), model: "m".repeat(64) }));
      await fakeApi(page, rows);
      await page.goto(PAGE);
      await expect(items(page)).toHaveCount(40);
      await noSideScroll(page);
      const last = items(page).last().getByRole("link");
      await last.focus();
      await expect(last).toBeInViewport({ ratio: 1 });
    });

    test("static server: read-only text, a way on, and no call to the job list", async ({ page }) => {
      const errs = watch(page);
      const calls = [];
      page.on("request", (r) => { if (r.url().includes("/api/runs")) calls.push(r.url()); });
      await page.goto(PAGE);
      const section = page.locator('[data-route="jobs"]');
      await expect(section).toContainText("read-only");
      await expect(section).toContainText("require robocoder serve");
      await expect(section.getByRole("link", { name: "View saved runs" })).toHaveAttribute("href", "#/");
      await expect(section.getByRole("button")).toHaveCount(0);
      await expect(page.locator("#app h1")).toBeFocused();
      await noSideScroll(page);
      expect(calls).toEqual([]);
      expect(errs).toEqual([]);
    });
  });
}

test("no jobs: says so and offers a new run", async ({ page }) => {
  const errs = watch(page, null);
  await fakeApi(page, []);
  await page.goto(PAGE);
  await expect(page.getByRole("status")).toContainText("No jobs");
  await expect(page.locator("#jobs-list")).toHaveCount(0);
  await page.locator("#app").getByRole("link", { name: "New run" }).click();
  await expect(page).toHaveURL(/#\/new$/);
  await expect(page.locator("#newrun-form")).toBeVisible();
  expect(errs).toEqual([]);
});

test("keyboard only: heading, New run, Refresh, then the jobs; Refresh shows new states and keeps focus", async ({ page }) => {
  const api = await fakeApi(page, JOBS.slice(2, 4));
  await page.goto(PAGE);
  await expect(items(page)).toHaveCount(2);
  await expect(page.locator("#app h1")).toBeFocused();
  await page.keyboard.press("Tab");
  await expect(page.locator("#app").getByRole("link", { name: "New run" })).toBeFocused();
  await page.keyboard.press("Tab");
  const refresh = page.getByRole("button", { name: "Refresh" });
  await expect(refresh).toBeFocused();
  api.list = () => ({ json: { runs: [job("c", { summary: { solved: true, attempts_used: 1 } })] } });
  await page.keyboard.press("Enter");
  await expect(page.locator("#jobs-list .job-status")).toHaveText(["Finished, solved"]);
  await expect(page.getByRole("status")).toContainText("1 job,");
  await expect(refresh).toBeFocused();
  await page.keyboard.press("Tab");
  await expect(items(page).first().getByRole("link")).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(new RegExp(`#/job/${id("c")}$`));
});

test("a refused list (403) and a failed one say what to do; Refresh recovers", async ({ page }) => {
  const api = await fakeApi(page, JOBS);
  const good = api.list;
  api.list = () => ({ status: 403, json: { error: "forbidden" } });
  await page.goto(PAGE);
  const section = page.locator('[data-route="jobs"]');
  await expect(section).toContainText("--allow-non-loopback");
  for (const bad of [{ status: 500, json: { error: "x" } }, { status: 200, body: "not json" }, { status: 200, json: { runs: "x" } }]) {
    api.list = () => bad;
    await page.getByRole("button", { name: "Refresh" }).click();
    await expect(section).toContainText("The job list could not be loaded");
    await expect(section).not.toContainText("--allow-non-loopback");
  }
  api.list = good;
  await page.getByRole("button", { name: "Refresh" }).click();
  await expect(items(page)).toHaveCount(7);
  await expect(section).not.toContainText("could not be loaded");
});

test("text from the server is shown as text, and unreadable rows are skipped", async ({ page }) => {
  const errs = watch(page, null);
  await fakeApi(page, [job("a", { status: "running", model: "<img src=x onerror=alert(1)>" }), null, 7, { status: "running" }, job("b", { run_id: "../x" }), job("c", { status: "paused" })]);
  await page.goto(PAGE);
  await expect(page.locator("#jobs-list .job-status")).toHaveText(["Running", "paused"]);
  await expect(items(page).first()).toContainText("<img src=x");
  await expect(page.locator("#jobs-list img")).toHaveCount(0);
  expect(errs).toEqual([]);
});

test("leaving while the list loads does not bring the page back", async ({ page }) => {
  const errs = watch(page, null);
  const api = await fakeApi(page, JOBS);
  let release;
  const held = new Promise((r) => { release = r; });
  await page.route("**/api/runs", async (r) => { await held; await r.fulfill(api.list()); });
  await page.goto(PAGE);
  await expect(page.locator("#app h1")).toBeFocused(); // the page does not wait for the list
  await page.locator("#nav-tasks").click();
  await expect(page.locator('[data-route="tasks"]')).toBeVisible();
  release();
  await page.waitForTimeout(100);
  await expect(page.locator('[data-route="tasks"]')).toBeVisible();
  await expect(page.locator('[data-route="jobs"]')).toHaveCount(0);
  expect(errs).toEqual([]);
});

test("static server: a focused link keeps focus when the read-only text arrives", async ({ page }) => {
  let release;
  const held = new Promise((r) => { release = r; });
  await page.route("**/api/session", async (r) => { await held; await r.fulfill({ status: 404, body: "" }); });
  await page.goto(PAGE);
  await expect(page.locator("#app h1")).toBeFocused();
  await page.keyboard.press("Tab");
  await expect(page.locator("#app a.btn")).toBeFocused();
  release();
  await expect(page.locator("#app a.btn")).toHaveText("View saved runs");
  await expect(page.locator("#app a.btn")).toBeFocused();
});

// The list has no finish time and keeps a job past its 1 h TTL until the next GET /api/runs/<id>, so this needs the real server.
test.describe("robocoder serve with a short TTL", () => {
  const TTL = 2;
  const script = `
import tempfile
from pathlib import Path
import robocoder.runs as runs
from robocoder.serve import make_server
runs.FINISHED_TTL_S = ${TTL}
with tempfile.TemporaryDirectory() as d:
    root = Path(d)
    (root / "web").symlink_to(Path("web").resolve())
    s = make_server(root=root, port=0)
    print(f"http://127.0.0.1:{s.server_address[1]}", flush=True)
    s.serve_forever(poll_interval=0.05)
`;
  let proc;
  let origin;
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

  const list = (page) => page.evaluate(async () => (await (await fetch("/api/runs")).json()).runs.map((r) => ({ id: r.run_id, status: r.status })));
  const startDemo = (page) => page.evaluate(async () => {
    const { csrf } = await (await fetch("/api/session")).json();
    const r = await fetch("/api/runs", { method: "POST", headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf, "X-Api-Key": "" }, body: JSON.stringify({ task_id: "cartpole_balance", agent: "scripted" }) });
    return (await r.json()).run_id;
  });

  test("a finished job is listed while the server can open it and hidden once it expired", async ({ page }) => {
    test.setTimeout(90000);
    await page.goto(`${origin}${PAGE}`);
    await expect(page.getByRole("status")).toContainText("No jobs");
    const run = await startDemo(page);
    await expect.poll(async () => (await list(page))[0].status, { timeout: 60000 }).toBe("finished");
    await page.getByRole("button", { name: "Refresh" }).click();
    await expect(page.locator("#jobs-list .job-status")).toHaveText(["Finished, not solved"]);
    await page.waitForTimeout(TTL * 1000 + 300);
    expect(await list(page), "the server still lists the expired job").toEqual([{ id: run, status: "finished" }]);
    await page.getByRole("button", { name: "Refresh" }).click();
    await expect(page.getByRole("status")).toContainText("No jobs");
    await expect(page.locator("#jobs-list")).toHaveCount(0);
  });
});
