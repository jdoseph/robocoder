import { test, expect } from "@playwright/test";

const url = "/web/index.html?data=" + encodeURIComponent("/web/fixtures/domrand.json") + "#/details/run/fixture-domrand";

test("run page lists the sampled held-out physics per seed", async ({ page }) => {
  await page.goto(url);
  await page.locator('button[data-attempt="2"]').click();
  const box = page.locator("#heldout-physics");
  await expect(box.locator("summary")).toHaveText("Held-out physics: 2 seeds randomized");
  await box.locator("summary").click();
  await expect(box.locator("thead th")).toHaveText(["#", "mass ×", "friction ×", "damping ×", "gain ×", "q noise σ", "qd noise σ", "latency (steps)"]);
  const rows = box.locator("tbody tr");
  await expect(rows).toHaveCount(2);
  expect(await rows.nth(0).locator("td").allTextContents()).toEqual(["1", "1.01", "0.962", "1.1", "1.07", "0.000934", "0.00381", "0"]);
  expect(await rows.nth(1).locator("td").allTextContents()).toEqual(["2", "0.932", "1.1", "0.85", "0.95", "0.0005", "0.0071", "1"]);
  await expect(page.locator("#heldout")).toHaveText("Held-out: ✓ pass (100%)");
});

test("attempts and legacy runs without randomization render no physics block or 'null'", async ({ page }) => {
  await page.goto(url);
  await page.locator('button[data-attempt="1"]').click();
  await expect(page.locator("#heldout-physics")).toHaveCount(0);
  expect(await page.locator("#detail").innerText()).not.toContain("null");
  await page.goto("/web/index.html?data=" + encodeURIComponent("/web/fixtures/index.json") + "#/details/run/fixture-claude-cartpole");
  await page.locator('button[data-attempt="1"]').click();
  await expect(page.locator("#heldout-physics")).toHaveCount(0);
});

test("tolerates malformed heldout_randomization without crashing", async ({ page }) => {
  const mkRun = (run_id, heldout_randomization) => ({
    run_id,
    agent: "claude",
    model: "default",
    task: "cartpole_balance",
    solved: true,
    attempts_used: 1,
    total_wall_seconds: 5.0,
    started_at: "2026-12-13T00:00:00Z",
    harness_version: "0.1.0",
    git_commit: "abc1234",
    heldout_passed: true,
    heldout_pass_rate: 1.0,
    stopped_reason: null,
    agent_errors: [],
    regrades: [],
    attempts: [
      {
        attempt: 1,
        passed: true,
        failure_reasons: [],
        agent_seconds: 1.0,
        eval_seconds: 1.0,
        message: "ok",
        controller_code: "def control(obs, t): return [0.0]",
        diff_from_previous: "",
        heldout_passed: true,
        heldout_pass_rate: 1.0,
        heldout_randomization,
      },
    ],
  });

  const runs = [
    mkRun("bad-non-array", "not-a-list"),
    mkRun("bad-only-junk", [null, 42, "str", []]),
    mkRun("bad-cells", [
      null,
      {
        body_mass_scale: "1.0",
        geom_friction_scale: true,
        joint_damping_scale: { nested: 1 },
        actuator_gain_scale: 1.05,
        sensor_noise_q_std: null,
        sensor_noise_qd_std: 0.0025,
        latency_steps: 1,
      },
      "junk",
    ]),
  ];

  const errors = [];
  page.on("pageerror", (err) => errors.push(err.message));
  await page.route("**/web/fixtures/domrand-malformed.json", (route) =>
    route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(runs) }),
  );

  for (const id of ["bad-non-array", "bad-only-junk"]) {
    await page.goto("/web/index.html?data=" + encodeURIComponent("/web/fixtures/domrand-malformed.json") + `#/details/run/${id}`);
    await expect(page.locator("#detail h2").first()).toHaveText("Passed");
    await expect(page.locator("#heldout-physics")).toHaveCount(0);
  }

  await page.goto("/web/index.html?data=" + encodeURIComponent("/web/fixtures/domrand-malformed.json") + "#/details/run/bad-cells");
  const box = page.locator("#heldout-physics");
  await expect(box.locator("summary")).toHaveText("Held-out physics: 1 seeds randomized");
  await box.locator("summary").click();
  await expect(box.locator("tbody tr")).toHaveCount(1);
  expect(await box.locator("tbody tr").nth(0).locator("td").allTextContents()).toEqual([
    "1", "-", "-", "-", "1.05", "-", "0.0025", "1",
  ]);
  expect(errors).toEqual([]);
});
