import { test, expect } from "@playwright/test";

test("regraded run displays regrade summary line and tolerates malformed regrades", async ({ page }) => {
  const runs = [
    {
      run_id: "regraded-flip",
      agent: "claude",
      model: "default",
      task: "cartpole_balance",
      solved: false,
      attempts_used: 1,
      total_wall_seconds: 12.0,
      started_at: "2026-12-10T00:00:00Z",
      harness_version: "0.1.0",
      git_commit: "abc1234",
      heldout_passed: null,
      heldout_pass_rate: null,
      stopped_reason: null,
      agent_errors: [],
      task_version: 2,
      task_hash: "a".repeat(64),
      regrades: [
        {
          regraded_at: "2026-12-13T10:30:00+00:00",
          git_commit: "def5678",
          previous: {
            solved: true,
            task_version: null,
            task_hash: null,
            heldout_passed: true,
            heldout_pass_rate: 1.0,
            heldout_mode: "public-dev",
            heldout_round: null,
            heldout_salt_fingerprint: null,
          },
          new: {
            solved: false,
            task_version: 2,
            task_hash: "a".repeat(64),
            heldout_passed: null,
            heldout_pass_rate: null,
            heldout_mode: "public-dev",
            heldout_round: null,
            heldout_salt_fingerprint: null,
          },
          failure_reasons: ["pole_fell"],
          message: "seed 0: pole angle exceeded limit",
        },
      ],
      attempts: [
        {
          attempt: 1,
          passed: true,
          failure_reasons: [],
          agent_seconds: 2.0,
          eval_seconds: 1.0,
          message: "all seeds passed",
          controller_code: "def control(obs, t): return [0.0]",
          diff_from_previous: "",
          heldout_passed: true,
          heldout_pass_rate: 1.0,
        },
      ],
    },
    {
      run_id: "legacy-no-version",
      agent: "claude",
      model: "default",
      task: "cartpole_balance",
      solved: false,
      attempts_used: 1,
      total_wall_seconds: 5.0,
      started_at: "2026-12-09T00:00:00Z",
      harness_version: "0.1.0",
      git_commit: "abc1234",
      heldout_passed: null,
      heldout_pass_rate: null,
      stopped_reason: null,
      agent_errors: [],
      regrades: [
        {
          regraded_at: "2026-12-13T10:30:00+00:00",
          previous: { solved: true },
          new: { solved: false },
          failure_reasons: [],
        },
      ],
      attempts: [],
    },
    {
      run_id: "malformed-regrades-str",
      agent: "agy",
      model: "default",
      task: "arm_reach",
      solved: true,
      attempts_used: 1,
      total_wall_seconds: 8.0,
      started_at: "2026-12-11T00:00:00Z",
      harness_version: "0.1.0",
      git_commit: "abc1234",
      heldout_passed: true,
      heldout_pass_rate: 1.0,
      stopped_reason: null,
      agent_errors: [],
      regrades: "not-a-list",
      attempts: [
        {
          attempt: 1,
          passed: true,
          failure_reasons: [],
          agent_seconds: 1.0,
          eval_seconds: 1.0,
          controller_code: "def control(obs, t): return [0.0, 0.0]",
          diff_from_previous: "",
        },
      ],
    },
    {
      run_id: "malformed-regrades-entries",
      agent: "scripted",
      model: "default",
      task: "arm_reach",
      solved: true,
      attempts_used: 1,
      total_wall_seconds: 6.0,
      started_at: "2026-12-12T00:00:00Z",
      harness_version: "0.1.0",
      git_commit: "abc1234",
      heldout_passed: true,
      heldout_pass_rate: 1.0,
      stopped_reason: null,
      agent_errors: [],
      regrades: [null, 42, "bad-entry"],
      attempts: [
        {
          attempt: 1,
          passed: true,
          failure_reasons: [],
          agent_seconds: 1.0,
          eval_seconds: 1.0,
          controller_code: "def control(obs, t): return [0.0, 0.0]",
          diff_from_previous: "",
        },
      ],
    },
  ];

  await page.route("**/web/fixtures/t3-regrade.json", (route) =>
    route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(runs) }),
  );

  await page.goto("/web/index.html?data=" + encodeURIComponent("/web/fixtures/t3-regrade.json") + "#/details/run/regraded-flip");

  const regradeNote = page.locator("p.regrade");
  await expect(regradeNote).toBeVisible();
  await expect(regradeNote).toHaveClass(/muted/);
  await expect(regradeNote).toContainText("regraded 2026-12-13 under task v2: not solved (pole_fell)");
  await expect(regradeNote).toContainText("was solved under an unrecorded task version");
  await expect(regradeNote).not.toContainText("v?");

  // Malformed regrades (non-list and non-object entries) render without error and omit p.regrade
  for (const id of ["malformed-regrades-str", "malformed-regrades-entries"]) {
    await page.goto("/web/index.html?data=" + encodeURIComponent("/web/fixtures/t3-regrade.json") + `#/details/run/${id}`);
    await expect(page.locator("h2").first()).toContainText("on arm_reach");
    await expect(page.locator("p.regrade")).toHaveCount(0);
    await expect(page.locator("p.error")).toHaveCount(0);
  }

  // Legacy result with no task_version anywhere: no "v?" and no dangling "under"
  await page.goto("/web/index.html?data=" + encodeURIComponent("/web/fixtures/t3-regrade.json") + "#/details/run/legacy-no-version");
  const legacy = page.locator("p.regrade");
  await expect(legacy).toBeVisible();
  await expect(legacy).toHaveText("regraded 2026-12-13: not solved · was solved under an unrecorded task version");
});
