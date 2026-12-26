// The name of a saved custom task beside its id on every page that shows the id: runs, run, leaderboard, details, jobs, demo.
import { test, expect } from "@playwright/test";
import { spawn } from "node:child_process";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

const python = process.env.ROBOCODER_PYTHON || "python3";
const repo = resolve(import.meta.dirname, "..", "..");
const A = "custom_ab12cd34ef56", B = "custom_0123456789ab", ID = "a".repeat(48);
const NAME = "Push the red block to the left edge of the table, then stop", LABEL = `${NAME} (${A})`;
const XSS = `<img src=x onerror="window.pwned=1"><b>bold</b>`;
const saved = JSON.parse(readFileSync(resolve(repo, "web/fixtures/workbench.json"), "utf8"))[0];
const RUNS = [A, B, "cartpole_balance"].map((task, i) => ({ ...saved, task, run_id: `run-${i}`, started_at: `2026-01-0${9 - i}T00:00:00Z` }));
const at = (hash) => `/web/index.html?data=${encodeURIComponent("/web/fixtures/named.json")}${hash}`;
const go = (page, hash) => page.evaluate((h) => { location.hash = h; }, hash);
test.use({ reducedMotion: "reduce", actionTimeout: 10000 });

// Saved runs of three tasks and a session as `robocoder serve` gives them. `api.names` can change between pages.
async function fake(page, { names = { [A]: NAME }, server = "robocoder", jobs = [], runs = RUNS } = {}) {
  const api = { names, sessions: 0, wait: null };
  await page.route("**/fixtures/named.json", (r) => r.fulfill({ json: runs, headers: { Server: server } }));
  await page.route("**/api/session", async (r) => {
    api.sessions += 1;
    const task_names = api.names;
    await api.wait;
    await r.fulfill({ json: { csrf: "tok", tasks: ["cartpole_balance", A, B], task_names, providers: ["anthropic"], capabilities: { loopback: true } } }).catch(() => {});
  });
  await page.route("**/api/runs", (r) => r.fulfill({ json: { runs: jobs } }));
  await page.route("**/api/runs/*", (r) => r.fulfill({ json: jobs[0] }));
  return api;
}
const job = (over) => ({ run_id: ID, kind: "run", status: "running", position: null, task: A, provider: "anthropic", model: "m", max_attempts: 2, error: null, summary: null, events: 1, last_event_id: 1, ...over });
// The page does not scroll sideways, and none of these texts is cut off.
const fits = async (page, ...texts) => {
  expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
  for (const t of texts) expect(await t.evaluate((n) => n.scrollWidth - n.clientWidth)).toBeLessThanOrEqual(0);
};

for (const viewport of [{ width: 1440, height: 900 }, { width: 390, height: 844 }]) {
  test.describe(`${viewport.width}px`, () => {
    test.use({ viewport });

    test("keyboard only: the runs list and the run page show the name and the id", async ({ page }) => {
      await fake(page);
      await page.goto(at("#/"));
      await expect(page.locator("#runcard h1")).toHaveText(LABEL);
      await expect(page.locator("#runcard h1")).toBeFocused();
      if (viewport.width === 390) {
        await page.locator("#drawer-toggle").focus();
        await page.keyboard.press("Enter");
      }
      const tasks = page.locator("#runlist .task");
      await expect(tasks).toHaveText([LABEL, B, "cartpole_balance"]);
      await fits(page, tasks.first());
      const link = page.getByRole("link", { name: LABEL });
      for (let i = 0; i < 20 && !(await link.evaluate((n) => n === document.activeElement)); i += 1) await page.keyboard.press("Tab");
      await expect(link).toBeFocused();
      await page.keyboard.press("Enter");
      await expect(page).toHaveURL(/#\/run\/run-0$/);
      await expect(page.locator("#runcard h1")).toHaveText(LABEL);
      await fits(page, page.locator("#runcard h1"));
      await go(page, "#/run/run-2");
      await expect(page.locator("#runcard h1")).toHaveText("cartpole_balance");
    });

    test("the leaderboard shows the name and the id in the table, its cells and the runs of the agent", async ({ page }) => {
      await fake(page);
      await page.goto(at("#/leaderboard"));
      const heads = page.locator("#bytask thead th");
      await expect(heads).toHaveText(["Agent", "cartpole_balance", B, LABEL]);
      await expect(heads.last()).toHaveAttribute("title", LABEL);
      const runs = page.locator("#agentpanel li .t");
      await expect(runs).toHaveText([LABEL, B, "cartpole_balance"]);
      await fits(page, heads.last(), runs.first());
      const cell = page.locator("#bytask").getByRole("link", { name: `, ${LABEL}: solved in 2 attempts` });
      await cell.focus();
      await page.keyboard.press("Enter");
      await expect(page.locator("#runcard h1")).toHaveText(LABEL);
    });

    test("the details pages show the name and the id", async ({ page }) => {
      await fake(page);
      await page.goto(at("#/details"));
      await expect(page.locator("#matrix th").last()).toHaveText(LABEL);
      await expect(page.locator("#trials td:nth-child(2)")).toHaveText(["cartpole_balance", B, LABEL]);
      await fits(page);
      await go(page, "#/details/run/run-0");
      await expect(page.locator("#app h2").first()).toHaveText(`claude (sonnet) on ${LABEL}`);
      await fits(page);
      await go(page, "#/details/run/run-1");
      await expect(page.locator("#app h2").first()).toHaveText(`claude (sonnet) on ${B}`);
    });

    test("jobs show the name and the id, and Refresh reads the names again", async ({ page }) => {
      const api = await fake(page, { jobs: [job(), job({ run_id: "b".repeat(48), tasks: [A, B], trials: 2 }), job({ run_id: "c".repeat(48), task: B })] });
      await page.goto(at("#/jobs"));
      const tasks = page.locator("#jobs-list .job-task");
      await expect(tasks).toHaveText([LABEL, `${LABEL} and 1 more task`, B]);
      await fits(page, tasks.nth(1));
      api.names = { [B]: "Reach" };
      await page.getByRole("button", { name: "Refresh" }).focus();
      await page.keyboard.press("Enter");
      await expect(tasks).toHaveText([A, `${A} and 1 more task`, `Reach (${B})`]);
      await expect(page.getByRole("button", { name: "Refresh" })).toBeFocused();
    });
  });
}

test("390px: a long name does not push the task list of the demo or of a new run out of its card", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await fake(page);
  for (const [hash, id] of [["#/start", "#demo-task"], ["#/new", "#nr-task"]]) {
    await page.goto(at(hash));
    await expect(page.locator(id).getByRole("option", { name: LABEL, includeHidden: true })).toHaveCount(1);
    const [box, card] = [await page.locator(id).boundingBox(), await page.locator("#app .card").boundingBox()];
    expect(box.x).toBeGreaterThanOrEqual(card.x);
    expect(box.x + box.width).toBeLessThanOrEqual(card.x + card.width);
  }
});

test("a live run of several tasks: the name in the heading, the trials and the status, as typed", async ({ page }) => {
  await page.addInitScript((id) => {
    sessionStorage.setItem("robocoder.live", JSON.stringify([{ id, token: "tok" }]));
    window.EventSource = class {
      constructor() { this.on = {}; this.readyState = 1; window.stream = this; }
      addEventListener(type, f) { this.on[type] = f; }
      close() { this.readyState = 2; }
    };
  }, ID);
  const many = { task: A, tasks: [A, "cartpole_balance"], trials: 2, max_attempts: 2 };
  await fake(page, { names: { [A]: "trial push" }, jobs: [job(many)] });
  await page.goto(at("#/run/live"));
  await page.waitForFunction(() => window.stream);
  await page.evaluate((evs) => { for (const [t, d] of evs) window.stream.on[t]({ data: JSON.stringify(d) }); },
    [["run_started", { ...many, agent: "claude", model: "default" }], ["trial_started", { task: A, trial: 0 }], ["attempt_started", { task: A, trial: 0, attempt: 1 }]]);
  await expect(page.locator("#runcard h1")).toHaveText(`trial push (${A}) and 1 more task`);
  await expect(page.locator(".trial-name").first()).toHaveText(`trial push (${A}), trial 1 of 2: running`);
  await expect(page.locator("#live [role=status]")).toContainText(`trial push (${A}), trial 1 of 2: attempt 1 is running.`);
});

test("a name is text, never markup; links keep the id; a removed name or deleted task falls back to the id", async ({ page }) => {
  const api = await fake(page, { names: { [A]: XSS } });
  for (const [hash, where] of [["#/", "#runcard h1"], ["#/leaderboard", "#bytask th:last-child"], ["#/details", "#matrix th:last-child"], ["#/details/run/run-0", "#app h2"]]) {
    await page.goto(at(hash));
    await expect(page.locator(where).first()).toContainText(`${XSS} (${A})`);
    expect(await page.locator("#app b, #app img[src=x]").count()).toBe(0);
  }
  await page.goto(at("#/start"));
  await expect(page.locator("#demo-task option")).toHaveText(["cartpole_balance", `${XSS} (${A})`, B]);
  await expect(page.locator("#demo-task option").nth(1)).toHaveAttribute("value", A);
  expect(await page.evaluate(() => window.pwned)).toBeUndefined();
  api.names = {};
  await go(page, "#/leaderboard");
  await expect(page.locator("#bytask th").last()).toHaveText(A);
});

test("published verdicts show the name of a custom task", async ({ page }) => {
  await fake(page);
  const verdict = { schema_version: 1, submission: "sub", status: "REJECTED", agent: "a", model: "m", task: A, reasons: [{ code: "unknown_task", message: "x" }] };
  await page.route("**/verdicts/index.json", (r) => r.fulfill({ json: { schema_version: 1, submissions: [verdict] }, headers: { Server: "robocoder" } }));
  await page.goto(at("#/leaderboard"));
  await page.getByRole("button", { name: "Show verdicts" }).click();
  await expect(page.locator("#submissions .job-sub").first()).toHaveText(`Submitted a, m, ${LABEL}`);
});

test("a static server is not asked for names, and one that does not answer does not hold the page back", async ({ page }) => {
  const api = await fake(page, { server: "nginx" });
  await page.goto(at("#/leaderboard"));
  await expect(page.locator("#bytask th").last()).toHaveText(A);
  expect(api.sessions).toBe(0);
  await page.unrouteAll();
  const slow = await fake(page);
  let answer;
  slow.wait = new Promise((r) => { answer = r; });
  await page.reload();
  await expect(page.locator("#bytask th").last()).toHaveText(A);
  expect(slow.sessions).toBe(1);
  answer();
});

test("a late answer does not bring an old name back", async ({ page }) => {
  const api = await fake(page, { names: { [A]: "Old" } });
  let answer;
  api.wait = new Promise((r) => { answer = r; });
  await page.goto(at("#/leaderboard"));
  await expect(page.locator("#bytask th").last()).toHaveText(A);
  Object.assign(api, { wait: null, names: { [A]: "New" } });
  await go(page, "#/");
  await expect(page.locator("#runcard h1")).toHaveText(`New (${A})`);
  const late = page.waitForResponse("**/api/session");
  answer();
  await (await late).finished();
  await page.waitForTimeout(100);
  await go(page, "#/?a=1"); // the same page: drawn again without asking
  await expect(page.locator("#strip [aria-current=step]")).toHaveAccessibleName(/^Attempt 1/);
  await expect(page.locator("#runcard h1")).toHaveText(`New (${A})`);
});

test("a rename shows on a live run that is the only run of a custom task", async ({ page }) => {
  await page.addInitScript((id) => sessionStorage.setItem("robocoder.live", JSON.stringify([{ id, token: "tok" }])), ID);
  const api = await fake(page, { names: {}, jobs: [job({ status: "queued", position: 1 })], runs: RUNS.slice(2) });
  await page.goto(at("#/run/live"));
  await expect(page.locator("#runcard h1")).toHaveText(A);
  await go(page, "#/tasks");
  await expect(page.locator("#app h1")).toHaveText("Tasks");
  api.names = { [A]: NAME };
  await go(page, "#/run/live");
  await expect(page.locator("#runcard h1")).toHaveText(LABEL);
});

test("robocoder serve: a rename shows on the leaderboard, a delete brings the id back", async ({ page }) => {
  const script = `
import json, sys, tempfile
from pathlib import Path
from robocoder.customtasks import register_spec
from robocoder.serve import make_server
from robocoder.spec import CustomTaskSpec
with tempfile.TemporaryDirectory() as d:
    (Path(d) / "web").symlink_to(Path("web").resolve())
    spec = {"rig": "block_push", "goal": "push", "target": [0.1, 0.2, 0], "tolerance": 0.05, "time_limit": 10}
    results = Path(d).resolve() / "results"
    task, _ = register_spec(CustomTaskSpec.from_json(json.dumps(spec)), results / "custom_specs")
    run = json.loads(Path("web/fixtures/workbench.json").read_text())[0]
    (results / "index.json").write_text(json.dumps([{**run, "task": task.name}]))
    s = make_server(root=Path(d), port=0)
    print(f"http://127.0.0.1:{s.server_address[1]}", flush=True)
    s.serve_forever(poll_interval=0.05)
`;
  const proc = spawn(python, ["-c", script], { cwd: repo, env: { ...process.env, PYTHONPATH: repo }, stdio: ["ignore", "pipe", "ignore"] });
  try {
    const origin = await new Promise((ok, fail) => { proc.stdout.once("data", (d) => ok(String(d).trim())); proc.once("exit", (c) => fail(new Error(`serve exited ${c}`))); });
    const head = page.locator("#bytask th").last();
    await page.goto(`${origin}/web/index.html#/leaderboard`);
    await expect(head).toHaveText(/^custom_[0-9a-f]{12}$/);
    const id = await head.textContent();
    await go(page, "#/tasks");
    await page.getByRole("button", { name: `Rename ${id}` }).click();
    await page.getByLabel("Name", { exact: true }).fill("Push right");
    await page.getByRole("button", { name: "Save name" }).click();
    await expect(page.locator(".task-name")).toHaveText("Push right");
    await expect(page.getByRole("link", { name: `Run Push right (${id})` })).toBeVisible();
    await go(page, "#/leaderboard");
    await expect(head).toHaveText(`Push right (${id})`);
    await go(page, "#/tasks");
    await page.getByRole("button", { name: /^Delete Push right/ }).click();
    await page.getByRole("button", { name: "Delete task" }).click();
    await expect(page.locator(".task-name")).toHaveCount(0);
    await go(page, "#/leaderboard");
    await expect(head).toHaveText(id);
  } finally {
    proc.kill();
  }
});
