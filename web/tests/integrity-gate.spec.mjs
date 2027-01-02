import { test, expect } from "@playwright/test";

const run = (id, extra = {}) => ({
  run_id: id, agent: "bot", model: "default", task: "cartpole_balance", solved: true, attempts_used: 1,
  total_wall_seconds: 5, started_at: "2026-01-01T00:00:00Z", harness_version: "0.1.0", git_commit: null,
  heldout_mode: "salted", stopped_reason: null, agent_errors: [], score: 1, attempts: [],
  provenance: { model: "m", model_source: "reported", cli_version: "1.0", max_attempts: 3, harness_dirty: false, harness_git_sha: "a".repeat(40) },
  chain: { head: "x", attempts: [{}] }, ...extra,
});

async function open(page, runs, gateJson) {
  await page.route("**/fixtures/gate-test.json", (r) => r.fulfill({ json: runs }));
  await page.route("**/fixtures/gate.json", (r) => (gateJson ? r.fulfill({ json: gateJson }) : r.fulfill({ status: 404, body: "" })));
  await page.goto("about:blank"); // hash-only navigation would not reload and would keep the previous gate.json
  await page.goto("/web/index.html?data=" + encodeURIComponent("/web/fixtures/gate-test.json") + "#/details");
}

test("preview banner lists exactly the unmet conditions", async ({ page }) => {
  await open(page, [run("a", { heldout_mode: "public-dev", provenance: null, chain: null })], { audit_ok: true, audit_detail: "21/21" });
  const banner = page.locator("#preview-banner");
  await expect(banner).toContainText("PREVIEW");
  const unmet = await banner.locator("li.unmet").evaluateAll((els) => els.map((e) => e.dataset.cond));
  expect(unmet).toEqual(["salted", "trials", "provenance", "verify"]);
  await expect(banner.locator('li.met[data-cond="audit"]')).toHaveCount(1);
  await expect(banner.locator('li[data-cond="cpu_limits"]')).toHaveClass(/met/);
  await expect(page.locator("#ranking-empty")).toBeVisible();
});

test("missing gate.json shows the audit condition as unmet", async ({ page }) => {
  await open(page, [run("a")], null);
  await expect(page.locator('#preview-banner li[data-cond="audit"]')).toHaveClass(/unmet/);
});

test("ranking shows Wilson CI and marks fewer than 5 trials as preview", async ({ page }) => {
  const runs = [0, 1, 2].map((i) => run("s" + i, { solved: i < 2, score: i < 2 ? 1 : 0.5 }));
  await open(page, runs, { audit_ok: true });
  const row = page.locator("#ranking tbody tr").first();
  await expect(row.locator(".ci")).toHaveText("67% [21%, 94%]");
  await expect(row.locator(".score-ci")).toContainText("[");
  await expect(row.locator(".preview-status")).toContainText("insufficient trials");
});

test("five trials rank, public-dev rows are excluded from the ranking", async ({ page }) => {
  const runs = [0, 1, 2, 3, 4].map((i) => run("s" + i, { solved: i === 0 ? false : true }));
  runs.push(run("pd", { agent: "legacy", heldout_mode: "public-dev", provenance: null, chain: null }));
  await open(page, runs, { audit_ok: true });
  await expect(page.locator("#ranking tbody tr")).toHaveCount(1);
  await expect(page.locator("#ranking tbody tr").first()).toContainText("ranked");
  await expect(page.locator("#ranking tbody tr").first().locator(".ci")).toHaveText("80% [38%, 96%]");
  await expect(page.locator("#ranking-note")).toContainText("1 public-dev");
  await expect(page.locator("#preview-banner li[data-cond='trials']")).toHaveClass(/unmet/); // legacy pair has 0 eligible trials
});

test("banner stays with only the verify condition unmet until gate.json records a passing robocoder verify", async ({ page }) => {
  const runs = [0, 1, 2, 3, 4].map((i) => run("s" + i));
  await open(page, runs, { audit_ok: true });
  await expect(page.locator("#preview-banner li[data-cond='verify']")).toBeVisible(); // evaluateAll does not wait
  const unmet = await page.locator("#preview-banner li.unmet").evaluateAll((els) => els.map((e) => e.dataset.cond));
  expect(unmet).toEqual(["verify"]);
});

test("verify condition is met only when gate.json says verify_ok (written by robocoder leaderboard)", async ({ page }) => {
  const runs = [0, 1, 2, 3, 4].map((i) => run("s" + i));
  await open(page, runs, { audit_ok: true, verify_ok: true, verify_detail: "all 5 published rows verified" });
  await expect(page.locator("#preview-banner")).toHaveCount(0); // gate fully open: no preview banner
  await open(page, runs, { audit_ok: true, verify_ok: false, verify_detail: "1 of 5 published rows fail verify" });
  await expect(page.locator("#preview-banner li.unmet[data-cond='verify']")).toContainText("fail verify");
});

test("provenance needs a clean harness and a full 40-hex sha (mirrors integrity.py, #98)", async ({ page }) => {
  const prov = (x) => ({ model: "m", model_source: "reported", cli_version: "1.0", max_attempts: 3, ...x });
  const bad = [
    { harness_dirty: true, harness_git_sha: "a".repeat(40) },
    { harness_git_sha: "a".repeat(40) },
    { harness_dirty: false, harness_git_sha: "abc123" },
    { harness_dirty: false, harness_git_sha: "A".repeat(40) },
    { harness_dirty: false },
  ];
  await open(page, bad.map((b, i) => run("p" + i, { provenance: prov(b) })), { audit_ok: true });
  await expect(page.locator("#preview-banner li[data-cond='provenance']")).toHaveClass(/unmet/);
  await expect(page.locator("#preview-banner li[data-cond='provenance']")).toContainText("5");
});

test("a salted row with a dirty harness is not ranked (isPublishable mirrors integrity.is_publishable)", async ({ page }) => {
  const runs = [0, 1, 2, 3, 4].map((i) => run("c" + i, { agent: "clean" }));
  runs.push(...[0, 1, 2, 3, 4].map((i) => run("d" + i, { agent: "dirty", provenance: { model: "m", model_source: "reported", cli_version: "1.0", max_attempts: 3, harness_dirty: true, harness_git_sha: "a".repeat(40) } })));
  await open(page, runs, { audit_ok: true });
  await expect(page.locator("#ranking tbody tr")).toHaveCount(1);
  await expect(page.locator("#ranking tbody tr").first()).toContainText("clean");
  await expect(page.locator("#preview-banner li[data-cond='provenance']")).toContainText("5 of 10");
});

test("a perfect pass rate over few completed jobs does not outrank more solves (mirrors leaderboard.ranking_table)", async ({ page }) => {
  const runs = [0, 1, 2, 3, 4].flatMap((i) => [
    run("fa" + i, { agent: "few", ...(i < 2 ? {} : { solved: false, stopped_reason: "agent_limit" }) }),
    run("ma" + i, { agent: "many", solved: i < 4, score: i < 4 ? 1 : 0.5 }),
    run("mb" + i, { agent: "many", task: "arm_reach", solved: i < 4, score: i < 4 ? 1 : 0.5 }),
  ]);
  await open(page, runs, { audit_ok: true });
  const rows = page.locator("#ranking tbody tr");
  await expect(rows.locator("td:nth-child(2)")).toHaveText(["many", "few"]);
  await expect(rows.locator(".completed-jobs")).toHaveText(["10 / 10", "2 / 10"]);
  await expect(rows.locator(".solved-jobs")).toHaveText(["8 / 10 (80%)", "2 / 10 (20%)"]);
  await expect(page.locator("#ranking-note")).toContainText("count as not solved");
  await expect(page.locator("#leaderboard tbody tr td:nth-child(1)")).toHaveText(["many", "few"]);
  await page.evaluate(() => { location.hash = "#/leaderboard"; });
  await expect(page.locator("#agents tbody .agent")).toHaveText(["many", "few"]);
  await expect(page.locator("#order-note")).toContainText("count as not solved");
});

test("the workbench keeps that order once every gate condition holds", async ({ page }) => {
  const runs = [0, 1, 2, 3, 4].flatMap((i) => [
    run("fa" + i, { agent: "few" }),
    run("ma" + i, { agent: "many", solved: i < 4, score: i < 4 ? 1 : 0.5 }),
    run("mb" + i, { agent: "many", task: "arm_reach", solved: i < 4, score: i < 4 ? 1 : 0.5 }),
  ]);
  await open(page, runs, { audit_ok: true, verify_ok: true });
  await page.evaluate(() => { location.hash = "#/leaderboard"; });
  await expect(page.locator("#agents thead th").first()).toHaveText("Rank");
  await expect(page.locator("#agents tbody .agent")).toHaveText(["many", "few"]);
});

test("the workbench rank is the rank of the ranking table when agents have unequal trial counts", async ({ page }) => {
  const ten = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9];
  const five = ten.slice(0, 5);
  const no = { solved: false, score: 0.5 };
  const runs = [ // pooled: more 10 / 15, even 6 / 10; mean over tasks: more 50%, even 60%
    ...ten.map((i) => run("ma" + i, { agent: "more" })), ...five.map((i) => run("mb" + i, { agent: "more", task: "arm_reach", ...no })),
    ...five.map((i) => run("ea" + i, { agent: "even" })), ...five.map((i) => run("eb" + i, { agent: "even", task: "arm_reach", ...(i ? no : {}) })),
  ];
  await open(page, runs, { audit_ok: true, verify_ok: true });
  await expect(page.locator("#ranking tbody td:nth-child(2)")).toHaveText(["more", "even"]);
  await page.evaluate(() => { location.hash = "#/leaderboard"; });
  await expect(page.locator("#agents thead th").first()).toHaveText("Rank");
  await expect(page.locator("#agents tbody .agent")).toHaveText(["more", "even"]);
  await expect(page.locator("#order-note")).toContainText("Rank order: solved / jobs");
});

test("a round row with a web call is not ranked, and its page says why and which rules applied (mirrors integrity.py)", async ({ page }) => {
  const runs = [0, 1, 2, 3, 4, 5].map((i) => run("s" + i));
  runs[5].web_audit = { status: "flagged", calls: { search_web: 2 }, refused: {}, flagged_calls: [1], unchecked_calls: [] };
  runs[5].provenance = { ...runs[5].provenance, timeout_s: 1200, web: { mode: "blocked", by: ["x"] } };
  runs[5].solved = false;
  await open(page, runs, { audit_ok: true });
  await expect(page.locator("#ranking tbody tr").first().locator(".ci")).toHaveText("100% [57%, 100%]"); // 5 of 5: the sixth is out
  await expect(page.locator("#ranking-note")).toContainText("1 web-flagged");
  const at = (id) => page.goto("/web/index.html?data=" + encodeURIComponent("/web/fixtures/gate-test.json") + "#/details/run/" + id);
  await at("s5");
  await expect(page.locator("#web-run-flag")).toHaveText("web tool used in a round without web: search_web x2");
  await expect(page.locator("#run-rules")).toHaveText("Rules of this run: 1200 s per agent call, no web");
  await at("s0");
  await expect(page.locator("h2", { hasText: "bot" })).toBeVisible();
  await expect(page.locator("#web-run-flag")).toHaveCount(0);
  await expect(page.locator("#run-rules")).toHaveCount(0);
});
