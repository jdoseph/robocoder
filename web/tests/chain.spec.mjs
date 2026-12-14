import { test, expect } from "@playwright/test";

const url = (dir, hash = "") => `/web/index.html?data=${encodeURIComponent(`/web/fixtures/${dir}/index.json`)}#/details/run/${hash}`;
// Fixture run ids are random per regeneration (scripts/make_chain_fixture.py): read it from the data file.
let RUN;
test.beforeAll(async ({ request }) => {
  RUN = (await (await request.get("/web/fixtures/chainfx/index.json")).json())[0].run_id;
});

test("chain badge: hashes recomputed client-side, replay bundles fetched and sha256-checked -> verified", async ({ page }) => {
  await page.goto(url("chainfx", RUN));
  const badge = page.locator("#chain-badge");
  await expect(badge).toHaveAttribute("data-status", "verified");
  await expect(badge).toHaveText(/chain verified/);
  await expect(badge).toHaveClass(/chain-ok/);
  await expect(page.locator("#chain-problems")).toHaveCount(0);
});

test("chain badge: tampered bundle bytes and edited controller code -> broken, problems listed", async ({ page }) => {
  await page.goto(url("chainbad", RUN));
  const badge = page.locator("#chain-badge");
  await expect(badge).toHaveAttribute("data-status", "broken");
  await expect(badge).toHaveText(/chain broken/);
  await expect(badge).toHaveClass(/chain-bad/);
  const problems = page.locator("#chain-problems");
  await expect(problems).toContainText("attempt 2: replay file sha256 mismatch");
  await expect(problems).toContainText("attempt 3: controller code does not match controller_sha256");
});

test("chain badge: forged hash field is caught without any bundle fetch", async ({ page }) => {
  await page.route("**/fixtures/chainfx/index.json", async (route) => {
    const runs = await (await route.fetch()).json();
    runs[0].chain.attempts[0].report_sha256 = "0".repeat(64);
    await route.fulfill({ json: runs });
  });
  await page.goto(url("chainfx", RUN));
  await expect(page.locator("#chain-badge")).toHaveAttribute("data-status", "broken");
  await expect(page.locator("#chain-problems")).toContainText("attempt 1: hash does not match its fields");
});

test("chain badge: unreachable bundles read as unverified (not verified, not broken)", async ({ page }) => {
  await page.route("**/replays/**", (route) => route.fulfill({ status: 404, body: "nope" }));
  await page.goto(url("chainfx", RUN));
  const badge = page.locator("#chain-badge");
  await expect(badge).toHaveAttribute("data-status", "unverified");
  await expect(badge).toHaveClass(/chain-na/);
});

test("runs without a chain show no chain badge", async ({ page }) => {
  await page.goto("/web/index.html?data=" + encodeURIComponent("/web/fixtures/replay.json") + "#/details/run/fixture-replay");
  await expect(page.locator("#replay-badge")).toBeVisible();
  await expect(page.locator("#chain-badge")).toHaveCount(0);
});

test("diagnostics panel: first failure, signal min/max/final and actuator clipping from the bundle", async ({ page }) => {
  await page.goto(url("chainfx", RUN));
  const d = page.locator("#diagnostics");
  await expect(d).toContainText("First failure: step 21, t=0.42 s, pole_fell");
  const row = d.locator("tr", { hasText: "pole_angle" }).first();
  await expect(row).toContainText("0.0905");
  await expect(row).toContainText("0.3735");
  await expect(d.locator("tr", { hasText: "u[0]" }).first()).toContainText("0");
  await expect(d).toContainText("Actuator clipping (limits -10 to 10): u[0] 0% (0/21)");
  await page.locator('button[data-attempt="2"]').click();
  await expect(page.locator("#diagnostics")).toContainText("First failure: step 21");
});

test("diagnostics panel is withheld when the bundle failed its sha256 check", async ({ page }) => {
  await page.goto(url("chainbad", RUN));
  await expect(page.locator("#chain-badge")).toHaveAttribute("data-status", "broken");
  await page.locator('button[data-attempt="2"]').click();
  await expect(page.locator("#diagnostics")).toHaveCount(0);
  await expect(page.locator("#diagnostics-note")).toContainText("not shown");
});

// agy review findings, reproduced first.
test("replay_file must be exactly replays/<run>/attempt_<n>.json.gz: percent-encoded traversal is never fetched", async ({ page }) => {
  const fetched = [];
  page.on("request", (r) => fetched.push(r.url()));
  await page.route("**/fixtures/chainfx/index.json", async (route) => {
    const runs = await (await route.fetch()).json();
    runs[0].chain.attempts[0].replay_file = "replays/..%2f..%2fchainbad/index.json";
    await route.fulfill({ json: runs });
  });
  await page.goto(url("chainfx", RUN));
  await expect(page.locator("#chain-badge")).toHaveAttribute("data-status", "broken");
  await expect(page.locator("#chain-problems")).toContainText("attempt 1: replay file path invalid");
  expect(fetched.filter((u) => u.includes("chainbad"))).toEqual([]);
});

test("a non-object chain value reads as broken, not as 'no chain'", async ({ page }) => {
  await page.route("**/fixtures/chainfx/index.json", async (route) => {
    const runs = await (await route.fetch()).json();
    runs[0].chain = "corrupted";
    await route.fulfill({ json: runs });
  });
  await page.goto(url("chainfx", RUN));
  await expect(page.locator("#chain-badge")).toHaveAttribute("data-status", "broken");
});

test("attempt numbers must line up with the chain: reordered attempts are broken and never show another attempt's diagnostics", async ({ page }) => {
  await page.route("**/fixtures/chainfx/index.json", async (route) => {
    const runs = await (await route.fetch()).json();
    runs[0].attempts.reverse();
    await route.fulfill({ json: runs });
  });
  await page.goto(url("chainfx", RUN));
  await expect(page.locator("#chain-badge")).toHaveAttribute("data-status", "broken");
  await expect(page.locator("#chain-problems")).toContainText("does not match chain attempt");
});

test("chain badge: a regraded row (task_hash changed, regrades[0].previous.task_hash = original) still verifies", async ({ page }) => {
  await page.route("**/fixtures/chainfx/index.json", async (route) => {
    const runs = await (await route.fetch()).json();
    const orig = runs[0].task_hash;
    runs[0].task_hash = "regraded-" + String(orig);
    runs[0].regrades = [{ regraded_at: "2026-12-15T00:00:00+00:00", git_commit: "abc", previous: { solved: runs[0].solved, score: runs[0].score, task_version: 1, task_hash: orig },
      new: { solved: runs[0].solved, score: runs[0].score, task_version: 2, task_hash: runs[0].task_hash }, failure_reasons: [], message: "" }];
    await route.fulfill({ json: runs });
  });
  await page.goto(url("chainfx", RUN));
  await expect(page.locator("#chain-badge")).toHaveAttribute("data-status", "verified");
});

test("chain badge: a regraded row whose original task hash is forged is broken", async ({ page }) => {
  await page.route("**/fixtures/chainfx/index.json", async (route) => {
    const runs = await (await route.fetch()).json();
    const orig = runs[0].task_hash;
    runs[0].task_hash = "regraded-" + String(orig);
    runs[0].regrades = [{ previous: { task_hash: "forged" }, new: { task_hash: runs[0].task_hash } }];
    await route.fulfill({ json: runs });
  });
  await page.goto(url("chainfx", RUN));
  await expect(page.locator("#chain-badge")).toHaveAttribute("data-status", "broken");
});
