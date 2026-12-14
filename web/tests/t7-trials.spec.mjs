import { test, expect } from "@playwright/test";

test("multi-trial leaderboard ranks by mean over complete trials and shows per-cell n", async ({ page }) => {
  const runs = [
    {
      run_id: "lucky-fail",
      agent: "lucky",
      model: "default",
      task: "cartpole_balance",
      solved: false,
      attempts_used: 3,
      total_wall_seconds: 20.0,
      started_at: "2026-01-01T00:00:00Z",
      harness_version: "0.1.0",
      git_commit: null,
      heldout_passed: false,
      heldout_pass_rate: 0.0,
      stopped_reason: null,
      agent_errors: [],
      attempts: [
        { attempt: 1, passed: false, failure_reasons: ["pole_fell"], agent_seconds: 1.0, eval_seconds: 1.0, controller_code: "def control(obs, t): return [0.0]", diff_from_previous: "" },
      ],
    },
    {
      run_id: "lucky-win",
      agent: "lucky",
      model: "default",
      task: "cartpole_balance",
      solved: true,
      attempts_used: 2,
      total_wall_seconds: 10.0,
      started_at: "2026-01-01T00:05:00Z",
      harness_version: "0.1.0",
      git_commit: null,
      heldout_passed: true,
      heldout_pass_rate: 1.0,
      stopped_reason: null,
      agent_errors: [],
      attempts: [
        { attempt: 1, passed: false, failure_reasons: ["pole_fell"], agent_seconds: 1.0, eval_seconds: 1.0, controller_code: "def control(obs, t): return [0.0]", diff_from_previous: "" },
        { attempt: 2, passed: true, failure_reasons: [], agent_seconds: 1.0, eval_seconds: 1.0, controller_code: "def control(obs, t): return [1.0]", diff_from_previous: "" },
      ],
    },
    {
      run_id: "lucky-limit",
      agent: "lucky",
      model: "default",
      task: "cartpole_balance",
      solved: false,
      attempts_used: 0,
      total_wall_seconds: 1.0,
      started_at: "2026-01-01T00:10:00Z",
      harness_version: "0.1.0",
      git_commit: null,
      stopped_reason: "agent_limit",
      agent_errors: [],
      attempts: [],
    },
    {
      run_id: "steady-1",
      agent: "steady",
      model: "default",
      task: "cartpole_balance",
      solved: true,
      attempts_used: 1,
      total_wall_seconds: 12.0,
      started_at: "2026-01-01T00:00:00Z",
      harness_version: "0.1.0",
      git_commit: null,
      heldout_passed: true,
      heldout_pass_rate: 1.0,
      stopped_reason: null,
      agent_errors: [],
      attempts: [
        { attempt: 1, passed: true, failure_reasons: [], agent_seconds: 1.0, eval_seconds: 1.0, controller_code: "def control(obs, t): return [1.0]", diff_from_previous: "" },
      ],
    },
  ];

  await page.route("**/web/fixtures/t7-trials.json", (route) =>
    route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(runs) }),
  );

  await page.goto("/web/index.html?data=" + encodeURIComponent("/web/fixtures/t7-trials.json") + "#/details");

  const rows = page.locator("#leaderboard tbody tr");
  await expect(rows).toHaveCount(2);
  // steady (100%) must rank above lucky (50%) even though lucky had a lucky win
  await expect(rows.nth(0).locator("td").nth(0)).toHaveText("steady");
  await expect(rows.nth(0).locator("td").nth(1)).toHaveText("1 / 1");
  await expect(rows.nth(0).locator("td").nth(4)).toHaveText("100%");

  await expect(rows.nth(1).locator("td").nth(0)).toHaveText("lucky");
  await expect(rows.nth(1).locator("td").nth(1)).toHaveText("1 / 2");
  await expect(rows.nth(1).locator("td").nth(4)).toHaveText("50%");

  const luckyCell = page.locator("#matrix a", { hasText: "1/2 (50%, best 2 att, 10s)" });
  await expect(luckyCell).toBeVisible();
  await luckyCell.click();
  await expect(page).toHaveURL(/#\/details\/run\/lucky-win/);
});
