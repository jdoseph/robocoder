import { test, expect } from "@playwright/test";

const url = "/web/index.html?data=" + encodeURIComponent("/web/fixtures/t1-errored.json");

test("leaderboard shows Incomplete / Agent errors columns and amber cell", async ({ page }) => {
  await page.goto(url + "#/details");
  // toHaveText retries until the async-rendered table exists (allTextContents raced and returned []).
  await expect(page.locator("#leaderboard thead th").nth(3)).toHaveText("Agent errors");
  await expect(page.locator("#leaderboard thead th").first()).toHaveText("Agent");
  await expect(page.locator("#leaderboard thead th").nth(1)).toHaveText("Trials solved");
  await expect(page.locator("#leaderboard thead th").nth(2)).toHaveText("Incomplete");
  const row = page.locator("#leaderboard tbody tr", { hasText: "limited" });
  await expect(row.locator("td").nth(1)).toHaveText("0 / 0");
  await expect(row.locator("td").nth(2)).toHaveText("1");
  await expect(row.locator("td").nth(3)).toHaveText("2");
  await expect(page.locator("#leaderboard tbody tr", { hasText: "loser" }).locator("td").nth(2)).toHaveText("0");
  await expect(page.locator("#incomplete-note")).toContainText(
    "Incomplete runs (agent crash or usage limit) are excluded from pass rate; they are not controller failures. Tokens and cost include them.");
  const cell = page.locator("#matrix a.warn");
  await expect(cell).toHaveText("⚠ incomplete: usage limit");
  await expect(page.locator("#matrix a.fail")).toHaveCount(1); // only the genuinely failed run
});

test("incomplete run detail: banner, agent errors table, no failed attempts", async ({ page }) => {
  await page.goto(url + "#/details");
  await page.locator("#matrix a.warn").click();
  await expect(page).toHaveURL(/#\/details\/run\/inc-run/);
  await expect(page.locator(".incomplete-banner")).toHaveText(
    "⚠ Run incomplete (usage limit) — excluded from pass rate, not a controller failure");
  await expect(page.locator(".agent-errors h2")).toHaveText("Agent errors (2)");
  await expect(page.locator(".agent-errors th")).toHaveText(["Before attempt", "Reason", "Agent time", "Message"]);
  const rows = page.locator(".agent-errors tbody tr");
  await expect(rows).toHaveCount(2);
  await expect(rows.nth(0)).toContainText("agent_failed");
  await expect(rows.nth(0)).toContainText("claude crashed");
  await expect(rows.nth(1)).toContainText("usage limit reached");
  await expect(page.getByText("No controller attempts were graded in this run")).toBeVisible();
  await expect(page.getByText("✗ Attempt")).toHaveCount(0);
});

test("legacy malformed agent_errors never render undefined/NaN", async ({ page }) => {
  const data = [{ run_id: "x", agent: "a", task: "t", solved: false, attempts_used: 0, stopped_reason: "agent_error",
    agent_errors: [{}], attempts: [] }];
  await page.route("**/web/fixtures/t1-legacy.json", (r) => r.fulfill({ contentType: "application/json", body: JSON.stringify(data) }));
  await page.goto("/web/index.html?data=" + encodeURIComponent("/web/fixtures/t1-legacy.json") + "#/details/run/x");
  const txt = await page.locator(".agent-errors").innerText();
  expect(txt).not.toMatch(/undefined|NaN/);
  await expect(page.locator(".incomplete-banner")).toContainText("agent crash");
});

test("complete and failed run pages render no stray 'null' text nodes", async ({ page }) => {
  for (const id of ["ok-run", "bad-run", "inc-run"]) {
    await page.goto(url + "#/details/run/" + id);
    await page.reload();
    await expect(page.locator(id === "inc-run" ? "#app .incomplete-banner" : "#app .viewer")).toBeVisible();
    const nulls = await page.locator("#app").evaluate((app) =>
      [...app.childNodes].filter((n) => n.nodeType === 3 && n.nodeValue.includes("null")).length);
    expect(nulls, id).toBe(0);
  }
});
