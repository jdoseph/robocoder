// "Outside submissions" at the bottom of #/leaderboard (web/pages/submissions.js, docs/SUBMISSIONS.md).
import { test, expect } from "@playwright/test";
import { spawn } from "node:child_process";
import { resolve } from "node:path";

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
const status = (page) => page.locator("#submissions > [role=status]");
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

for (const viewport of [{ width: 390, height: 844 }, { width: 1440, height: 900 }]) {
  test(`a submission that calls itself claude is marked as submitted and stays out of claude's row (${viewport.width}px)`, async ({ page }) => {
    const errs = watch(page);
    await page.setViewportSize(viewport);
    const evil = `claude<img src=x onerror=window.pwned=1>${"z".repeat(120)}`;
    await publish(page, index([eligible({ agent: "claude", model: "default" }), eligible({ submission: "dave", agent: evil }), rejected()]));
    await page.goto(PAGE);
    const agents = await page.locator("#agents").innerHTML();
    await button(page).click();
    await expect(items(page)).toHaveCount(3);
    await expect(items(page).locator(".submitted")).toHaveText(["Submitted", "Submitted", "Submitted"]);
    for (const mark of await items(page).locator(".submitted").all()) await expect(mark).toBeVisible();
    await expect(items(page).nth(0).locator(".job-sub").first()).toHaveText("Submitted claude, default, cartpole_balance");
    await expect(items(page).nth(1)).toContainText(`Submitted ${evil}`);
    await expect(page.locator("#submissions")).toContainText("Agent and model names are the submitter's own and are not checked");
    await expect(page.locator("#submissions img")).toHaveCount(0);
    expect(await page.evaluate(() => window.pwned)).toBeUndefined();
    expect(await page.locator("#agents").innerHTML()).toBe(agents);
    expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
    const over = await page.locator("#submissions").evaluate((s) => [...s.querySelectorAll("*")].filter((n) => n.getBoundingClientRect().right > s.getBoundingClientRect().right + 1).map((n) => n.outerHTML.slice(0, 80)));
    expect(over).toEqual([]);
    expect(errs).toEqual([]);
    if (process.env.SHOTS_DIR) await page.locator("#submissions").screenshot({ path: `${process.env.SHOTS_DIR}/submitted-${viewport.width}.png` });
  });
}

test("a board without our own results still shows outside submissions", async ({ page }) => {
  await page.route("**/web/fixtures/workbench.json", (r) => r.fulfill({ json: [] }));
  await publish(page, index([verdict()]));
  await open(page);
  await expect(page.locator("#no-results h1")).toHaveText("No results yet.");
  await expect(page.getByRole("region", { name: "Outside submissions" })).toHaveCount(1);
  await expect(page.locator("#submissions")).not.toContainText("ranking above"); // there is none on this page
  await expect(items(page)).toHaveCount(1);
  if (process.env.SHOTS_DIR) await page.screenshot({ path: `${process.env.SHOTS_DIR}/empty.png` });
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

// "Publish verdicts", against the real endpoint on a temporary root (tests/support/export_serve.py).
test.describe("publishing", () => {
  test.describe.configure({ mode: "serial" }); // one server: the first test needs it without verdicts
  let proc, origin;
  test.beforeAll(async () => {
    proc = spawn(process.env.ROBOCODER_PYTHON || "python3", [resolve(import.meta.dirname, "support", "export_serve.py")], { stdio: ["ignore", "pipe", "pipe"] });
    origin = await new Promise((ok, fail) => {
      let out = "";
      const timer = setTimeout(() => fail(new Error("serve did not start: " + out)), 30000);
      proc.on("exit", (c) => fail(new Error("serve exited " + c + ": " + out)));
      for (const s of [proc.stdout, proc.stderr]) s.on("data", (d) => {
        out += d;
        const m = out.match(/http:\/\/127\.0\.0\.1:(\d+)/);
        if (m) { clearTimeout(timer); ok(m[0]); }
      });
    });
  });
  test.afterAll(() => proc?.kill("SIGINT")); // SIGINT so the temp root is removed

  const send = (page) => page.getByRole("button", { name: "Publish verdicts" });
  const file = (page) => page.getByLabel("Verdicts file (index.json)");
  const text = (page) => page.getByLabel("Verdicts JSON");
  const replaceAll = (page) => page.getByRole("checkbox", { name: "Replace all published verdicts" });
  const result = (page) => page.locator("#verdicts-status");
  const said = (page) => result(page).locator(".wf-status-text");
  const names = (page) => result(page).locator(".wf-status-detail");
  const show = async (page, query = "") => {
    await page.goto(`${origin}/web/index.html${query}#/leaderboard`);
    await button(page).click();
  };
  const upload = (json, name = "index.json") => ({ name, mimeType: "application/json", buffer: Buffer.from(typeof json === "string" ? json : JSON.stringify(json)) });

  for (const viewport of [{ width: 390, height: 844 }, { width: 1440, height: 900 }]) {
    test(`choosing the file and publishing it by keyboard shows the verdicts (${viewport.width}px)`, async ({ page }) => {
      const errs = [];
      page.on("pageerror", (e) => errs.push(String(e)));
      await page.setViewportSize(viewport);
      await show(page);
      if (viewport.width === 390) await expect(status(page)).toHaveText("No submission verdicts are published here.");
      await expect(page.locator("#verdicts-publish")).toContainText("added to the published verdicts");
      await expect(replaceAll(page)).not.toBeChecked();
      await file(page).setInputFiles(upload(index([verdict(), rejected()])));
      await expect(text(page)).toHaveValue(/alice_cartpole/);
      await file(page).focus();
      await page.keyboard.press("Tab");
      await expect(text(page)).toBeFocused();
      await page.keyboard.press("Tab");
      await expect(replaceAll(page)).toBeFocused();
      await page.keyboard.press("Tab");
      await expect(send(page)).toBeFocused();
      await page.keyboard.press("Enter");
      if (viewport.width === 390) {
        await expect(said(page)).toHaveText("Published: 2 added, 0 updated.");
        await expect(names(page)).toHaveText("Added: alice_cartpole, bob_arm.");
      } else await expect(said(page)).toHaveText("Nothing changed: 0 added, 0 updated, 2 unchanged."); // the same index again
      await expect(result(page)).toHaveAttribute("role", "status");
      await expect(send(page)).toBeFocused();
      await expect(items(page)).toHaveCount(2);
      await expect(status(page)).toHaveText("2 submissions: 1 verified, 1 rejected.");
      await expect(text(page)).toHaveValue("");
      expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
      const over = await page.locator("#submissions").evaluate((s) => [...s.querySelectorAll("*")].filter((n) => n.getBoundingClientRect().right > s.getBoundingClientRect().right + 1).map((n) => n.outerHTML.slice(0, 80)));
      expect(over).toEqual([]);
      for (const c of [file(page), text(page), replaceAll(page).locator(".."), send(page)]) expect((await c.boundingBox()).height).toBeGreaterThanOrEqual(44);
      expect(errs).toEqual([]);
      if (process.env.SHOTS_DIR) await page.locator("#submissions").screenshot({ path: `${process.env.SHOTS_DIR}/publish-${viewport.width}.png` });
      await page.reload();
      await button(page).click();
      await expect(items(page)).toHaveCount(2); // it is in the file, not only on the page
    });
  }

  test("pasted JSON is published; an error is shown as text and keeps the pasted text and the published verdicts", async ({ page }) => {
    await show(page);
    await text(page).fill(JSON.stringify(index([verdict({ submission: "pasted" })])));
    await send(page).click();
    await expect(said(page)).toHaveText("Published: 1 added, 0 updated.");
    const bad = JSON.stringify(index([verdict({ status: "<img src=x onerror=window.pwned=1>" })]));
    await text(page).fill(bad);
    await send(page).click();
    await expect(result(page)).toContainText("Not published: ");
    await expect(result(page)).toContainText("<img src=x");
    await expect(result(page)).toHaveAttribute("data-kind", "error");
    await expect(page.locator("#submissions img")).toHaveCount(0);
    await expect(text(page)).toHaveValue(bad);
    await expect(items(page).locator("h3")).toHaveText(["alice_cartpole", "bob_arm", "pasted"]);
  });

  test("a merge says what was added, updated and not used; replacing is a choice that is off again afterwards", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await show(page);
    const evil = `<img src=x onerror=window.pwned=1>${"y".repeat(120)}`;
    await text(page).fill(JSON.stringify(index([
      verdict({ submission: evil }), rejected({ verified_at: "2026-12-21T00:00:00Z" }), verdict({ verified_at: "2026-12-01T00:00:00Z" }),
    ])));
    await send(page).click();
    await expect(said(page)).toHaveText("Published: 1 added, 1 updated, 1 not used.");
    await expect(names(page)).toHaveText(`Added: ${evil}. Updated: bob_arm. Not used, because the published verdict is newer: alice_cartpole.`);
    await expect(page.locator("#submissions img")).toHaveCount(0);
    await expect(items(page)).toHaveCount(4);
    expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
    if (process.env.SHOTS_DIR) await page.locator("#submissions").screenshot({ path: `${process.env.SHOTS_DIR}/merge-390.png` });

    await text(page).fill(JSON.stringify(index(Array.from({ length: 12 }, (_, i) => verdict({ submission: `s${i}` })))));
    await replaceAll(page).focus();
    await page.keyboard.press("Space");
    await expect(replaceAll(page)).toBeChecked();
    await send(page).click();
    await expect(said(page)).toHaveText("Replaced all published verdicts with 12 verdicts.");
    await expect(names(page)).toBeHidden();
    await expect(items(page)).toHaveCount(12);
    await expect(replaceAll(page)).not.toBeChecked();

    await text(page).fill(JSON.stringify(index(Array.from({ length: 12 }, (_, i) => verdict({ submission: `t${i}` })))));
    await send(page).click();
    await expect(names(page)).toHaveText("Added: t0, t1, t2, t3, t4, t5, t6, t7, t8, t9 and 2 more.");
    await expect(items(page)).toHaveCount(24);
  });

  test("a merge says which submissions were in the published index more than once", async ({ page }) => {
    await show(page);
    const twice = verdict({ submission: "<b>twice" });
    await text(page).fill(JSON.stringify(index([twice, twice, verdict({ submission: "once" })])));
    await replaceAll(page).check();
    await send(page).click();
    await expect(items(page)).toHaveCount(3);

    await text(page).fill(JSON.stringify(index([verdict({ submission: "once" })])));
    await send(page).click();
    await expect(said(page)).toHaveText("Published: 0 added, 0 updated, 1 unchanged, 1 with duplicates removed.");
    await expect(names(page)).toHaveText("Published more than once before, now once: <b>twice.");
    await expect(items(page)).toHaveCount(2);

    await text(page).fill(JSON.stringify(index([verdict({ submission: "once" })])));
    await send(page).click();
    await expect(said(page)).toHaveText("Nothing changed: 0 added, 0 updated, 1 unchanged.");
  });

  test("when the published index cannot be read, the error says how to replace it and the choice stays", async ({ page }) => {
    await page.route("**/api/submissions/verdicts", (r) => r.request().headers()["x-publish-mode"] === "merge" ? r.fulfill({ status: 409, json: { error: "cannot be read <b>" } }) : r.fulfill({ status: 500, json: { error: "disk" } }));
    await show(page);
    await text(page).fill(JSON.stringify(index([verdict()])));
    await send(page).click();
    await expect(said(page)).toHaveText("Not published: cannot be read <b>");
    await replaceAll(page).check();
    await send(page).click();
    await expect(said(page)).toHaveText("Not published: disk");
    await expect(replaceAll(page)).toBeChecked();
  });

  test("nothing is sent without text, or twice while the server is busy", async ({ page }) => {
    let calls = 0, release;
    const held = new Promise((ok) => { release = ok; });
    await page.route("**/api/submissions/verdicts", async (r) => { calls++; await held; await r.fulfill({ status: 400, json: { error: "no" } }); });
    await show(page);
    await send(page).click();
    await expect(result(page)).toContainText("choose the file or paste its text first");
    expect(calls).toBe(0);
    await text(page).fill("{}");
    await send(page).click();
    await expect(send(page)).toHaveAttribute("aria-disabled", "true");
    await send(page).press("Enter");
    release();
    await expect(result(page)).toHaveText("Not published: no");
    expect(calls).toBe(1);
  });

  test("the same file can be chosen again after it was corrected", async ({ page }) => {
    await show(page);
    await file(page).setInputFiles(upload("{"));
    await expect(text(page)).toHaveValue("{");
    const chooser = page.waitForEvent("filechooser");
    await file(page).click();
    await expect(file(page)).toHaveValue(""); // otherwise Chrome sends no change event for the same path
    await (await chooser).setFiles(upload(index([])));
    await expect(text(page)).toHaveValue(/schema_version/);
  });

  test("a file that is not UTF-8 is refused, not repaired", async ({ page }) => {
    await show(page);
    const [head, tail] = JSON.stringify(index([verdict({ submission: "SPLIT" })])).split("SPLIT");
    await file(page).setInputFiles({ name: "index.json", mimeType: "application/json", buffer: Buffer.concat([Buffer.from(head + "a"), Buffer.from([0xff]), Buffer.from(tail)]) });
    await expect(result(page)).toHaveText("Not published: the file could not be read as UTF-8 text.");
    await expect(text(page)).toHaveValue("");
  });

  test("not offered where publishing is refused or would not change this list", async ({ page }) => {
    await page.route("**/api/session", async (r) => {
      const json = await (await r.fetch()).json();
      await r.fulfill({ json: { ...json, capabilities: { ...json.capabilities, loopback: false } } });
    });
    const asked = page.waitForResponse("**/api/session");
    await show(page);
    await (await asked).finished();
    await expect(status(page)).not.toHaveText("Loading verdicts…");
    await page.evaluate(() => new Promise((r) => setTimeout(r, 200))); // time to add the form, if it wrongly would
    await expect(send(page)).toHaveCount(0);
    await page.unroute("**/api/session");
    await show(page, `?data=${encodeURIComponent("/web/fixtures/workbench.json")}`); // this list is not results/verdicts/index.json
    await expect(status(page)).toHaveText("No submission verdicts are published here.");
    await expect(send(page)).toHaveCount(0);
  });

  test("not offered on a static server, which is not asked for a session", async ({ page }) => {
    const asked = [];
    page.on("request", (r) => { if (r.url().includes("/api/")) asked.push(r.url()); });
    await page.route("**/results/verdicts/index.json", (r) => r.fulfill({ json: index([verdict()]) }));
    await page.goto("/web/index.html#/leaderboard");
    await button(page).click();
    await expect(items(page)).toHaveCount(1);
    await expect(send(page)).toHaveCount(0);
    expect(asked).toEqual([]);
  });
});
