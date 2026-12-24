// "Outside submissions" at the bottom of #/leaderboard (web/pages/submissions.js, docs/SUBMISSIONS.md).
import { test, expect } from "@playwright/test";

const PAGE = `/web/index.html?data=${encodeURIComponent("/web/fixtures/workbench.json")}#/leaderboard`;
const INDEX = "**/web/fixtures/verdicts/index.json"; // next to the data file, like results/verdicts/index.json

const verdict = (over = {}) => ({
  schema_version: 1, submission: "alice_cartpole", status: "VERIFIED", reasons: [], notes: ["held-out seeds not re-run"],
  run_id: "a1", agent: "claude", model: "claude-sonnet-4-6", task: "cartpole_balance", task_version: 4, task_hash: "x", solved: true, score: 1,
  heldout_mode: "public-dev", heldout_verified: false, ranking_eligible: false, seeds_replayed: 3, verified_at: "2026-12-20T00:30:00Z", ...over,
});
const eligible = (over = {}) => verdict({ submission: "carol_arm", heldout_mode: "salted", heldout_verified: true, ranking_eligible: true, ...over });
const rejected = (over = {}) => verdict({
  submission: "bob_arm", status: "REJECTED", solved: false, task: "arm_reach",
  reasons: [{ code: "bad_hash_chain", message: "result.json has no hash chain" }, { code: "leak_flag", message: "attempt 1: missing leak_audit record" }], ...over,
});
const index = (submissions, over = {}) => ({ schema_version: 1, submissions, ...over });

function watch(page) {
  const errs = [];
  page.on("console", (m) => { if (m.type() === "error") errs.push(m.text()); });
  page.on("pageerror", (e) => errs.push(String(e)));
  return errs;
}
const publish = (page, json) => page.route(INDEX, (r) => r.fulfill({ json }));
const button = (page) => page.locator("#submissions").getByRole("button", { name: "Show verdicts" });
const items = (page) => page.locator("#submissions-list > li");
const status = (page) => page.locator("#submissions [role=status]");
async function open(page) {
  await page.goto(PAGE);
  await button(page).click();
}

test("the section is last on the leaderboard, states the ranking rule and asks for nothing until opened", async ({ page }) => {
  const errs = watch(page);
  const asked = [];
  page.on("request", (r) => { if (r.url().includes("/verdicts/")) asked.push(r.url()); });
  await page.goto(PAGE);
  const section = page.locator("#lb > section").last();
  await expect(section).toHaveAttribute("id", "submissions");
  await expect(section.getByRole("heading", { level: 2 })).toHaveText("Outside submissions");
  await expect(section).toContainText("Only submissions that are verified and ranking-eligible can rank");
  await expect(section).toContainText("pull request checks are never ranking-eligible");
  await expect(button(page)).toHaveAttribute("aria-expanded", "false");
  expect(asked).toEqual([]);
  expect(errs).toEqual([]);
});

test("verified and rejected submissions: name, agent, model, task, status and reasons", async ({ page }) => {
  const errs = watch(page);
  await publish(page, index([verdict(), rejected(), eligible()]));
  await page.goto(PAGE);
  await expect(button(page)).toBeVisible();
  const ranking = await page.locator("#agents").innerHTML();
  await button(page).click();
  await expect(items(page)).toHaveCount(3);
  await expect(status(page)).toHaveText("3 submissions: 2 verified, 1 rejected.");
  const [a, b, c] = [items(page).nth(0), items(page).nth(1), items(page).nth(2)];
  await expect(a.getByRole("heading", { level: 3 })).toHaveText("alice_cartpole");
  await expect(a).toContainText("claude, claude-sonnet-4-6, cartpole_balance");
  await expect(a.locator(".job-status")).toHaveText("Verified, not ranking-eligible");
  await expect(b.locator(".job-status")).toHaveText("Rejected");
  await expect(b).toContainText("arm_reach");
  await expect(b.locator("li")).toHaveText([
    "The run record does not match its hash chain: result.json has no hash chain",
    "The leak audit is missing or not clean: attempt 1: missing leak_audit record",
  ]);
  await expect(c.locator(".job-status")).toHaveText("Verified, ranking-eligible");
  expect(await page.locator("#agents").innerHTML()).toBe(ranking);
  expect(errs).toEqual([]);
});

test("strings are shown as text, never as markup, and control characters are dropped", async ({ page }) => {
  const errs = watch(page);
  const evil = "<img src=x onerror=window.pwned=1>";
  await publish(page, index([rejected({ submission: evil, agent: evil, model: "a\u202eb\nc", task: evil, reasons: [{ code: "constructor", message: evil }] })], { scope_errors: [evil] }));
  await open(page);
  await expect(items(page)).toHaveCount(1);
  await expect(items(page).locator("h3")).toHaveText(evil);
  await expect(items(page).locator("li")).toHaveText([evil]); // an unknown code shows only its message
  expect(await items(page).textContent()).toContain("a b c");
  await expect(page.locator("#submissions img")).toHaveCount(0);
  expect(await page.evaluate(() => window.pwned)).toBeUndefined();
  expect(errs).toEqual([]);
});

test("malformed entries are left out and counted; the rest are shown", async ({ page }) => {
  const errs = watch(page);
  const bad = [
    null, 7, "x", [], {}, verdict({ submission: "" }), verdict({ submission: { a: 1 } }), verdict({ status: "verified" }), verdict({ schema_version: 2 }),
    verdict({ reasons: "no" }), verdict({ reasons: [{ code: "leak_flag", message: "x" }] }), rejected({ reasons: [] }), rejected({ reasons: [null] }), rejected({ reasons: [{ code: 1, message: "x" }] }),
    // each of these is otherwise ranking-eligible, and SubmissionVerdict.from_dict refuses it
    ...[{ reasons: null }, { notes: "x" }, { notes: null }, { notes: [1] }, { seeds_replayed: -1 }, { seeds_replayed: null }, { verified_at: 3 }, { agent: { a: 1 } }, { model: 5 }, { task: [] }, { run_id: 1 }, { task_hash: 1 },
      { heldout_mode: 1 }, { score: "1" }, { solved: "yes" }, { task_version: "4" }, { heldout_verified: null }, { ranking_eligible: "true" }].map(eligible),
  ];
  await publish(page, index([...bad, verdict({ agent: null, model: undefined, task: "" })]));
  await open(page);
  await expect(items(page)).toHaveCount(1);
  await expect(items(page)).toContainText("agent not recorded, model not recorded, task not recorded");
  await expect(status(page)).toHaveText("1 submission: 1 verified, 0 rejected. 32 entries could not be read and are left out, so nothing in this index can rank.");
  expect(errs).toEqual([]);
});

test("one malformed entry blocks ranking for the whole index, like load_verdicts_index", async ({ page }) => {
  await publish(page, index([eligible(), null]));
  await open(page);
  await expect(items(page).locator(".job-status")).toHaveText("Verified, not ranking-eligible");
  await expect(status(page)).toHaveText("1 submission: 1 verified, 0 rejected. 1 entry could not be read and is left out, so nothing in this index can rank.");
});

test("ranking-eligible is shown only when every rule of can_rank holds", async ({ page }) => {
  await publish(page, index([
    eligible({ ranking_eligible: false }), eligible({ heldout_verified: false }), eligible({ heldout_mode: "public-dev" }), eligible({ submission: "../x" }), eligible({ submission: "index.json" }), rejected({ ranking_eligible: true, heldout_verified: true, heldout_mode: "salted" }),
  ]));
  await open(page);
  await expect(items(page).locator(".job-status")).toHaveText([...Array(5).fill("Verified, not ranking-eligible"), "Rejected"]);
});

test("scope errors are listed and nothing in that index is ranking-eligible", async ({ page }) => {
  const scope = "files under submissions/ must be placed inside submissions/<name>/: submissions/x.txt";
  await publish(page, index([eligible()], { scope_errors: [scope] }));
  await open(page);
  await expect(page.locator("#submissions-scope")).toContainText("nothing in it can rank");
  await expect(page.locator("#submissions-scope li")).toHaveText([scope]);
  await expect(items(page).locator(".job-status")).toHaveText("Verified, not ranking-eligible");
});

test("a scope_errors field of the wrong type also blocks ranking", async ({ page }) => {
  await publish(page, index([eligible()], { scope_errors: "oops" }));
  await open(page);
  await expect(page.locator("#submissions-scope")).toContainText("nothing in it can rank");
  await expect(items(page).locator(".job-status")).toHaveText("Verified, not ranking-eligible");
});

test("the default page reads results/verdicts/index.json", async ({ page }) => {
  await page.route("**/results/verdicts/index.json", (r) => r.fulfill({ json: index([verdict()]) }));
  await page.goto("/web/index.html#/leaderboard");
  await button(page).click();
  await expect(items(page)).toHaveCount(1);
});

test("a missing index says that no verdicts are published", async ({ page }) => {
  await open(page); // the fixtures have no verdicts/ folder: a real 404
  await expect(status(page)).toHaveText("No submission verdicts are published here.");
  await expect(items(page)).toHaveCount(0);
});

for (const [name, reply, text] of [
  ["an empty index", { json: index([]) }, "No submission verdicts are published here."],
  ["text that is not JSON", { body: "<!doctype html>" }, "The submission verdicts could not be read."],
  ["another schema version", { json: index([verdict()], { schema_version: 2 }) }, "The submission verdicts could not be read."],
  ["submissions that is not a list", { json: index({ a: 1 }) }, "The submission verdicts could not be read."],
  ["a JSON null", { json: null }, "The submission verdicts could not be read."],
  ["a server error", { status: 500, body: "" }, "The submission verdicts could not be read."],
]) {
  test(`${name}: a short line and no list`, async ({ page }) => {
    await page.route(INDEX, (r) => r.fulfill(reply));
    await open(page);
    await expect(status(page)).toHaveText(text);
    await expect(items(page)).toHaveCount(0);
  });
}

test("keyboard: Enter opens and closes the list, focus stays on the button", async ({ page }) => {
  await publish(page, index([verdict()]));
  await page.goto(PAGE);
  await button(page).focus();
  await page.keyboard.press("Enter");
  await expect(items(page)).toHaveCount(1);
  const hide = page.locator("#submissions").getByRole("button", { name: "Hide verdicts" });
  await expect(hide).toBeFocused();
  await expect(hide).toHaveAttribute("aria-expanded", "true");
  await page.keyboard.press("Enter");
  await expect(items(page)).toHaveCount(0);
  await expect(button(page)).toBeFocused();
  await expect(button(page)).toHaveAttribute("aria-expanded", "false");
});

test("closing before the answer arrives keeps the list closed", async ({ page }) => {
  let release;
  const held = new Promise((r) => { release = r; });
  await page.route(INDEX, async (r) => { await held; await r.fulfill({ json: index([verdict()]) }); });
  await open(page);
  await expect(status(page)).toHaveText("Loading verdicts…");
  await page.locator("#submissions button").click();
  const answered = page.waitForResponse(INDEX);
  release();
  await (await answered).finished();
  await page.evaluate(() => new Promise((r) => setTimeout(r, 100)));
  await expect(items(page)).toHaveCount(0);
  await expect(status(page)).toHaveText("");
});

test.describe("390px", () => {
  test.use({ viewport: { width: 390, height: 844 } });
  test("long names and messages wrap, nothing scrolls sideways", async ({ page }) => {
    const long = "x".repeat(128);
    await publish(page, index([rejected({ submission: long, model: long, reasons: [{ code: "leak_flag", message: long }] }), verdict()], { scope_errors: [long] }));
    await open(page);
    await expect(items(page)).toHaveCount(2);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
    const over = await page.locator("#submissions").evaluate((s) => [...s.querySelectorAll("*")].filter((n) => n.getBoundingClientRect().right > s.getBoundingClientRect().right + 1 || n.scrollWidth > n.clientWidth + 1 && n.clientWidth).map((n) => n.outerHTML.slice(0, 80)));
    expect(over).toEqual([]);
    expect((await page.locator("#submissions button").boundingBox()).height).toBeGreaterThanOrEqual(44);
    if (process.env.SHOTS_DIR) await page.locator("#submissions").screenshot({ path: `${process.env.SHOTS_DIR}/390.png` });
  });
});
