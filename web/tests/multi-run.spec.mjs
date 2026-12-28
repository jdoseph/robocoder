// A run of several tasks or trials (#129): the run page groups its attempts by task and trial, and #/jobs counts over all trials.
import { test, expect } from "@playwright/test";
import { spawn } from "node:child_process";
import { resolve } from "node:path";

const DATA = `/web/index.html?data=${encodeURIComponent("/web/fixtures/workbench.json")}`;
const ID = "a".repeat(48);
const KEY = "sk-ant-test-0123456789abcdefghij";
const TASKS = ["arm_reach", "block_push"];
const SNAP = { run_id: ID, kind: "run", status: "running", position: null, task: "arm_reach", tasks: TASKS, trials: 2, provider: "claude", model: "default", max_attempts: 2, error: null, summary: null, events: 1, last_event_id: 1 };

const strip = (page) => page.locator("#strip");
const group = (page, name) => strip(page).getByRole("group", { name });
const tiles = (page, name) => group(page, name).locator("li > *");
const labels = (page, name) => tiles(page, name).evaluateAll((ns) => ns.map((n) => n.getAttribute("aria-label")));
const line = (page) => page.locator("#runcard .line");
const noSideScroll = async (page) => expect(await page.evaluate(() => {
  const s = document.querySelector("#strip");
  return Math.max(document.documentElement.scrollWidth - innerWidth, s ? s.scrollWidth - s.clientWidth : 0);
})).toBeLessThanOrEqual(0);

// The run page of a run this tab started, as after a reload. Events are sent by the test: push(type, data).
async function open(page, over = {}) {
  const errs = [];
  page.on("pageerror", (e) => errs.push(String(e)));
  await page.addInitScript((id) => {
    sessionStorage.setItem("robocoder.live", JSON.stringify([{ id, token: "tok" }]));
    window.EventSource = class {
      constructor() { this.on = {}; this.readyState = 1; window.stream = this; }
      addEventListener(type, f) { this.on[type] = f; }
      close() { this.readyState = 2; }
    };
  }, ID);
  await page.route("**/api/session", (r) => r.fulfill({ json: { csrf: "c", tasks: TASKS, providers: ["anthropic"] } }));
  await page.route(`**/api/runs/${ID}`, (r) => r.fulfill({ json: { ...SNAP, ...over } }));
  await page.goto(`${DATA}#/run/live`);
  await page.waitForFunction(() => window.stream);
  await expect(page.locator("#runcard h1")).toBeVisible();
  const push = (...events) => page.evaluate((evs) => { for (const [t, d] of evs) window.stream.on[t]?.({ data: JSON.stringify({ type: t, ...d }) }); }, events);
  return { errs, push };
}
const started = ["run_started", { task: "arm_reach", tasks: TASKS, trials: 2, agent: "claude", model: "default", max_attempts: 2 }];
const trial = (at, attempts, end) => [["trial_started", { ...at, agent: "claude", model: "default", max_attempts: 2 }],
  ...attempts.flatMap((passed, i) => [["attempt_started", { ...at, attempt: i + 1, call: i + 1 }], ["agent_done", { ...at, attempt: i + 1 }],
    ["attempt_finished", { ...at, attempt: i + 1, passed, message: `${at.task} t${at.trial} a${i + 1}` }]]),
  ...(end ? [["trial_finished", { ...at, attempts_used: attempts.length, ...end }]] : [])];
const SOLVED = { solved: true, stopped_reason: null }, OUT = { solved: false, stopped_reason: "max_attempts" };
const A0 = { task: "arm_reach", trial: 0 }, A1 = { task: "arm_reach", trial: 1 }, B0 = { task: "block_push", trial: 0 }, B1 = { task: "block_push", trial: 1 };

for (const viewport of [{ width: 1440, height: 900 }, { width: 390, height: 844 }]) {
  test.describe(`${viewport.width}px`, () => {
    test.use({ viewport });

    test("attempts are grouped by task and trial, and the text says which one is running", async ({ page }) => {
      const { errs, push } = await open(page);
      await push(started, ...trial(A0, [false, true], SOLVED), ...trial(A1, [false]), ["attempt_started", { ...A1, attempt: 2 }]);
      await expect(page.locator("#runcard h1")).toHaveText("arm_reach and 1 more task");
      await expect(strip(page).getByRole("group")).toHaveCount(4);
      await expect(strip(page).locator(".trial-name")).toHaveText(["arm_reach, trial 1 of 2: solved", "arm_reach, trial 2 of 2: running", "block_push, trial 1 of 2: not started", "block_push, trial 2 of 2: not started"]);
      await expect.poll(() => labels(page, /^arm_reach, trial 1/)).toEqual(["Attempt 1, failed", "Attempt 2, passed"]);
      await expect.poll(() => labels(page, /^arm_reach, trial 2/)).toEqual(["Attempt 1, failed", "Attempt 2, running, showing"]);
      await expect.poll(() => labels(page, /^block_push, trial 1/)).toEqual(["Attempt 1, not started", "Attempt 2, not started"]);
      await expect(line(page)).toHaveText("claude is on attempt 2 of 2 (arm_reach, trial 2 of 2).");
      await expect(page.locator("#live [role=status]")).toContainText("arm_reach, trial 2 of 2: attempt 2 is running.");
      await expect(page.locator("#result")).toContainText("arm_reach, trial 2 of 2");
      await expect(page.locator("#runlist a[aria-current=true]")).toContainText("arm_reach and 1 more task");
      await expect(page.locator("#runlist a[aria-current=true] .sub")).toHaveText("claude, arm_reach, trial 2 of 2, attempt 2 of 2");
      await noSideScroll(page);

      await push(["attempt_finished", { ...A1, attempt: 2, passed: false, message: "x" }], ["trial_finished", { ...A1, attempts_used: 2, ...OUT }], ...trial(B0, []));
      await expect(line(page)).toHaveText("claude is on attempt 1 of 2 (block_push, trial 1 of 2).");
      await push(["attempt_started", { ...B0, attempt: 1 }]);
      await expect.poll(() => labels(page, /^block_push, trial 1/)).toEqual(["Attempt 1, running, showing", "Attempt 2, not started"]);
      await expect(page.locator("#run-foreman")).toHaveAttribute("data-expr", "focused"); // not a retry: it is the first attempt of this trial
      await push(["attempt_finished", { ...B0, attempt: 1, passed: true }], ["trial_finished", { ...B0, attempts_used: 1, ...SOLVED }], ...trial(B1, [false, false], OUT),
        ["run_finished", { solved: false, attempts_used: 7, stopped_reason: "max_attempts" }]);
      await expect(line(page)).toHaveText("claude solved 2 of 4 trials.");
      await expect(page.locator("#runlist a[aria-current=true] .sub")).toHaveText("claude, solved 2 of 4 trials");
      await expect(page.locator("#live")).toHaveCount(0);
      expect(errs).toEqual([]);
    });
  });
}

test("each tile opens its own attempt, by mouse and with the arrow keys across trials", async ({ page }) => {
  const { push } = await open(page);
  await push(started, ...trial(A0, [false, false], OUT), ...trial(A1, [true], SOLVED), ...trial(B0, [false]));
  const showing = strip(page).locator("a[aria-current=step]");
  await expect(showing).toHaveCount(1);
  await tiles(page, /^arm_reach, trial 1/).nth(1).click();
  await expect(page.locator("#result")).toContainText("arm_reach t0 a2");
  await expect(page.locator("#result")).toContainText("arm_reach, trial 1 of 2");
  await page.keyboard.press("ArrowRight");
  await expect(page.locator("#result h2")).toHaveText("Attempt 1 passed");
  await expect(page.locator("#result")).toContainText("arm_reach, trial 2 of 2");
  await page.keyboard.press("ArrowRight");
  await expect(page.locator("#result")).toContainText("block_push t0 a1");
  await expect(showing).toHaveCount(1);
});

test("a trial that ended without a verdict reads stopped while the next one runs, and a retried attempt has one tile", async ({ page }) => {
  const { push } = await open(page);
  await push(started, ["trial_started", A0], ["attempt_started", { ...A0, attempt: 1 }], ["trial_finished", { ...A0, attempts_used: 0, solved: false, stopped_reason: "agent_error" }],
    ["trial_started", A1], ["attempt_started", { ...A1, attempt: 1, call: 1 }], ["attempt_finished", { ...A1, attempt: 1, passed: false, error: "agent_failed", message: "first call" }],
    ["attempt_started", { ...A1, attempt: 1, call: 2 }]);
  await expect(strip(page).locator(".trial-name").first()).toHaveText("arm_reach, trial 1 of 2: stopped early");
  await expect.poll(() => labels(page, /^arm_reach, trial 1/)).toEqual(["Attempt 1, stopped", "Attempt 2, not started"]);
  await expect.poll(() => labels(page, /^arm_reach, trial 2/)).toEqual(["Attempt 1, running, showing", "Attempt 2, not started"]);
  await expect(line(page)).toHaveText("claude is on attempt 1 of 2 (arm_reach, trial 2 of 2).");
  await push(["cancelled", { ...A1, attempts_used: 0 }], ["trial_finished", { ...A1, attempts_used: 0, solved: false, stopped_reason: "cancelled" }], ["run_finished", { solved: false, attempts_used: 0, stopped_reason: "cancelled" }]);
  await expect(line(page)).toHaveText("claude was stopped. It solved 0 of 4 trials.");
  await expect(strip(page).locator(".trial-name")).toHaveText([/stopped early$/, /trial 2 of 2: stopped$/, /not started$/, /not started$/]);
});

test("a run that a server error or Stop cut short says so, next to the trials it solved", async ({ page }) => {
  const { push } = await open(page);
  const sub = page.locator("#runlist a[aria-current=true] .sub");
  await push(started, ...trial(A0, [true], SOLVED), ["trial_started", A1], ["attempt_started", { ...A1, attempt: 1 }], ["run_finished", { solved: false, stopped_reason: "server_error" }]);
  await expect(line(page)).toHaveText("claude stopped early. It solved 1 of 4 trials.");
  await expect(sub).toHaveText("claude, stopped early, solved 1 of 4 trials");
  await expect(strip(page).locator(".trial-name")).toHaveText([/solved$/, /stopped early$/, /not started$/, /not started$/]);
});

test("a run cancelled while it waited reads stopped, with no trial started", async ({ page }) => {
  const { push } = await open(page, { status: "queued", position: 1 });
  await expect(line(page)).toHaveText("claude is queued, position 1.");
  await push(["cancelled", { attempts_used: 0 }], ["run_finished", { solved: false, attempts_used: 0, stopped_reason: "cancelled" }]);
  await expect(line(page)).toHaveText("claude was stopped. It solved 0 of 4 trials.");
  await expect(page.locator("#runlist a[aria-current=true] .sub")).toHaveText("claude, stopped, solved 0 of 4 trials");
  await expect(strip(page).locator(".trial-name")).toHaveText(Array(4).fill(/not started$/));
});

test("between two trials nothing is called running", async ({ page }) => {
  const { push } = await open(page);
  await push(started, ...trial(A0, [false, true], SOLVED));
  await expect(line(page)).toHaveText("claude has finished arm_reach, trial 1 of 2.");
  await expect(page.locator("#live strong")).toHaveText("arm_reach, trial 1 of 2 has ended.");
  await expect(page.locator("#runlist a[aria-current=true] .sub")).toHaveText("claude, arm_reach, trial 1 of 2 has ended");
});

test("after a reload that lost the oldest events, a past trial is not called not started", async ({ page }) => {
  const { push } = await open(page); // the server keeps the last 2000 events
  await push(["attempt_finished", { ...A1, attempt: 1, passed: false }], ["attempt_started", { ...A1, attempt: 2 }]);
  await expect(strip(page).locator(".trial-name")).toHaveText([/trial 1 of 2: ended$/, /trial 2 of 2: running$/, /not started$/, /not started$/]);
  await expect.poll(() => labels(page, /^arm_reach, trial 1/)).toEqual(["Attempt 1, no record", "Attempt 2, no record"]);
  await expect.poll(() => labels(page, /^arm_reach, trial 2/)).toEqual(["Attempt 1, no record", "Attempt 2, running, showing"]);
  await push(["attempt_finished", { ...A1, attempt: 2, passed: true }], ["trial_finished", { ...A1, attempts_used: 2, ...SOLVED }], ...trial(B0, [true], SOLVED), ...trial(B1, [false, false], OUT),
    ["run_finished", { solved: false, attempts_used: 7, stopped_reason: "max_attempts" }]);
  await expect(line(page)).toHaveText("claude solved at least 2 of 4 trials.");
});

test("many trials scroll in their own box: the running one is in view, and focus and scroll survive an update", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const { push } = await open(page, { trials: 8 });
  const evs = [["run_started", { ...started[1], trials: 8 }]];
  for (let t = 0; t < 8; t++) evs.push(...trial({ task: "arm_reach", trial: t }, [false, false], OUT));
  await push(...evs, ["trial_started", B0], ["attempt_started", { ...B0, attempt: 1 }]);
  await expect(strip(page).getByRole("group")).toHaveCount(16);
  const inBox = (loc) => loc.evaluate((n) => { const b = document.querySelector("#strip").getBoundingClientRect(), r = n.getBoundingClientRect(); return r.top >= b.top - 1 && r.bottom <= b.bottom + 1; });
  await expect.poll(() => inBox(strip(page).locator("a[aria-current=step]"))).toBe(true);
  expect((await strip(page).boundingBox()).height).toBeLessThan(420);
  const first = tiles(page, /^arm_reach, trial 1 of 8/).first();
  await first.focus();
  const top = await strip(page).evaluate((n) => n.scrollTop);
  await push(["attempt_finished", { ...B0, attempt: 1, passed: false }]);
  await expect(tiles(page, /^block_push, trial 1 of 8/).first()).toHaveAttribute("aria-label", "Attempt 1, failed, showing");
  await expect(first).toBeFocused();
  expect(await strip(page).evaluate((n) => n.scrollTop)).toBe(top);
  // the 3 px focus ring with its 2 px offset fits between a tile and the edge that cuts it off
  expect(await first.evaluate((n) => n.getBoundingClientRect().left - document.querySelector("#strip").getBoundingClientRect().left)).toBeGreaterThanOrEqual(5);
  await strip(page).focus();
  await expect(strip(page)).toBeFocused(); // the keyboard can scroll it
  await noSideScroll(page);
});

test("one task with one trial keeps the plain strip and texts", async ({ page }) => {
  const { push } = await open(page, { tasks: ["arm_reach"], trials: 1 });
  await push(["run_started", { task: "arm_reach", agent: "claude", model: "default", max_attempts: 2 }], ["attempt_started", { attempt: 1 }]);
  await expect(page.locator("ol#strip > li")).toHaveCount(2);
  await expect(page.locator("#runcard h1")).toHaveText("arm_reach");
  await expect(line(page)).toHaveText("claude is on attempt 1 of 2.");
  await expect(page.locator("#live strong")).toHaveText("Attempt 1 is running.");
  await expect(page.locator("#runcard")).not.toContainText("trial");
});

test("one task with one trial: an attempt started again after a failed agent call is not a new attempt (#130)", async ({ page }) => {
  const { errs, push } = await open(page, { tasks: ["arm_reach"], trials: 1, max_attempts: 3 });
  const sub = page.locator("#runlist a[aria-current=true] .sub");
  const strong = page.locator("#live strong");
  const all = () => strip(page).locator("li > *").evaluateAll((ns) => ns.map((n) => n.getAttribute("aria-label")));
  const failedCall = (attempt, call) => [["attempt_started", { attempt, call }], ["agent_done", { attempt, ok: false }], ["attempt_finished", { attempt, passed: false, error: "agent_failed", message: "first call" }]];
  await push(["run_started", { task: "arm_reach", agent: "claude", model: "default", max_attempts: 3 }], ...failedCall(1, 1));
  await expect.poll(all).toEqual(["Attempt 1, failed, showing", "Attempt 2, not started", "Attempt 3, not started"]);
  await push(["attempt_started", { attempt: 1, call: 2 }]);
  await expect(line(page)).toHaveText("claude is on attempt 1 of 3.");
  await expect.poll(all).toEqual(["Attempt 1, running, showing", "Attempt 2, not started", "Attempt 3, not started"]);
  await expect(page.locator("#result")).toHaveText("Attempt 1 is running");
  await expect(strong).toHaveText("Attempt 1 is running.");
  await expect(sub).toHaveText("claude, attempt 1 of 3");
  await expect(page.locator("#run-foreman")).toHaveAttribute("data-expr", "focused"); // not a retry

  await push(["attempt_finished", { attempt: 1, passed: false, message: "graded" }], ...failedCall(2, 3), ["attempt_started", { attempt: 2, call: 4 }]);
  await expect(line(page)).toHaveText("claude is on attempt 2 of 3."); // 4 calls, but not the last attempt
  await expect.poll(all).toEqual(["Attempt 1, failed", "Attempt 2, running, showing", "Attempt 3, not started"]);
  await page.keyboard.press("ArrowLeft");
  await expect(page.locator("#result")).toContainText("graded");
  await page.keyboard.press("ArrowRight");
  await expect(page.locator("#result h2")).toHaveText("Attempt 2 is running");
  await push(["attempt_finished", { attempt: 2, passed: true }], ["run_finished", { solved: true, attempts_used: 2, stopped_reason: "solved" }]);
  await expect(line(page)).toHaveText("claude solved the task on attempt 2.");
  await expect(sub).toHaveText("claude, solved in 2");
  expect(errs).toEqual([]);
});

test("one task with one trial and one attempt: the heading calls it the last one only once it started", async ({ page }) => {
  const { push } = await open(page, { tasks: ["arm_reach"], trials: 1, max_attempts: 1 });
  await expect(line(page)).toHaveText("claude is on attempt 1 of 1.");
  await push(["attempt_started", { attempt: 1, call: 1 }]);
  await expect(line(page)).toHaveText("claude is on its last attempt.");
});

test("one task with one trial: after a reload that lost the oldest events, the attempt keeps its number (#130)", async ({ page }) => {
  const { push } = await open(page, { tasks: ["arm_reach"], trials: 1 });
  await push(["attempt_started", { attempt: 2, call: 2 }]);
  await expect(line(page)).toHaveText("claude is on its last attempt.");
  await expect(page.locator("#live strong")).toHaveText("Attempt 2 is running.");
  await expect(page.locator("#runlist a[aria-current=true] .sub")).toHaveText("claude, attempt 2 of 2");
});

test("task names from the server are shown as text", async ({ page }) => {
  const evil = "<img src=x onerror=alert(1)>";
  const { errs, push } = await open(page, { task: evil, tasks: [evil, "arm_reach"], trials: 1 });
  await push(["trial_started", { task: evil, trial: 0 }], ["attempt_started", { task: evil, trial: 0, attempt: 1 }]);
  await expect(line(page)).toHaveText(`claude is on attempt 1 of 2 (${evil}).`);
  await expect(strip(page).locator(".trial-name").first()).toHaveText(`${evil}: running`);
  await expect(page.locator("#runcard img, #runlist img[src=x]")).toHaveCount(0);
  expect(errs).toEqual([]);
});

test("#/jobs names the tasks and trials and counts attempts over all of them", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const done = (used) => ({ status: "finished", summary: { solved: false, attempts_used: used, stopped_reason: "max_attempts" } });
  const rows = [
    { tasks: ["arm_reach"], ...done(4) },
    { ...done(7) },
    { tasks: ["arm_reach", "block_push", "pick_place"], trials: 1 },
    { tasks: ["arm_reach"], trials: 1, ...done(2) },
    { tasks: undefined, trials: undefined, ...done(1) }, // a server without these fields
  ].map((over, i) => ({ ...SNAP, run_id: String(i).repeat(48), ...over }));
  await page.route("**/api/session", (r) => r.fulfill({ json: { csrf: "c", tasks: TASKS, providers: ["anthropic"] } }));
  await page.route("**/api/runs", (r) => r.fulfill({ json: { runs: rows } }));
  await page.route("**/api/runs/*", (r) => r.fulfill({ json: rows[0] }));
  await page.goto(`${DATA}#/jobs`);
  await expect(page.locator("#jobs-list .job-task")).toHaveText(["arm_reach", "arm_reach and 1 more task", "arm_reach and 2 more tasks", "arm_reach", "arm_reach"]);
  await expect(page.locator("#jobs-list .job-sub")).toHaveText([
    "claude, default, 1 task, 2 trials, 4 of 4 attempts",
    "claude, default, 2 tasks, 2 trials each, 7 of 8 attempts",
    "claude, default, 3 tasks, 1 trial each, up to 6 attempts",
    "claude, default, 2 of 2 attempts",
    "claude, default, 1 of 2 attempts"]);
  await noSideScroll(page);
});

test("robocoder serve: a run with 2 trials from the form, on the run page, after a reload and in the jobs list", async ({ page }) => {
  test.setTimeout(150000);
  const repo = resolve(import.meta.dirname, "..", "..");
  const proc = spawn(process.env.ROBOCODER_PYTHON || "python3", [resolve(import.meta.dirname, "support", "scripted_serve.py"), "slow"], { env: { ...process.env, PYTHONPATH: repo }, stdio: ["ignore", "pipe", "pipe"] });
  try {
    const origin = await new Promise((ok, fail) => {
      let out = "";
      const timer = setTimeout(() => fail(new Error("serve did not start: " + out)), 30000);
      proc.on("exit", (c) => fail(new Error(`serve exited ${c}: ${out}`)));
      for (const s of [proc.stdout, proc.stderr]) s.on("data", (d) => { out += d; const m = out.match(/http:\/\/127\.0\.0\.1:\d+/); if (m) { clearTimeout(timer); ok(m[0]); } });
    });
    await page.goto(`${origin}${DATA}#/new`);
    await page.locator("#nr-task").selectOption("cartpole_balance");
    await page.locator("#nr-model").selectOption({ label: "Another model" });
    await page.locator("#nr-model-other").fill("claude-test-1");
    await page.locator("#nr-key").fill(KEY);
    await page.locator("#nr-attempts").fill("2");
    await page.locator("#nr-advanced > summary").click();
    await page.locator("#nr-trials").fill("2");
    await page.locator("#nr-start").click();
    await expect(page.locator("#live [role=status]")).toContainText("trial 2 of 2: attempt 1 is running.", { ignoreCase: true, timeout: 90000 });
    const ended = async () => {
      await expect(line(page)).toContainText("solved 0 of 2 trials.", { timeout: 90000 });
      await expect(strip(page).locator(".trial-name")).toHaveText(["Trial 1 of 2: not solved", "Trial 2 of 2: not solved"]);
      await expect(strip(page).locator("a[aria-label*=failed]")).toHaveCount(4);
    };
    await ended();
    await page.reload();
    await ended();
    await page.goto(`${origin}${DATA}#/jobs`);
    await expect(page.locator("#jobs-list .job-sub")).toHaveText("anthropic, claude-test-1, 1 task, 2 trials, 4 of 4 attempts");
  } finally { proc.kill(); }
});

test("an attempt whose controller could not be read does not blame the agent call for the missing video (#138)", async ({ page }) => {
  const { errs, push } = await open(page);
  await push(started, ["trial_started", { ...A0, agent: "claude", model: "default", max_attempts: 2 }], ["attempt_started", { ...A0, attempt: 1, call: 1 }]);
  await expect(page.locator("#no-clip")).toContainText("The video appears here when the attempt has been graded.");
  await push(["attempt_finished", { ...A0, attempt: 1, passed: false, error: "controller_unreadable", message: "controller.py could not be read" }]);
  await expect(page.locator("#no-clip")).toContainText("No video for this attempt. It ended before a controller was graded.");
  expect(errs).toEqual([]);
});
