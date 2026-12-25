// A failed GET /api/session (issue #126): only a 404 means that there is no API. Any other failure offers Retry.
import { test, expect } from "@playwright/test";

const at = (hash) => `/web/index.html?data=${encodeURIComponent("/web/fixtures/workbench.json")}${hash}`;
const SESSION = { csrf: "tok", tasks: ["cartpole_balance"], providers: ["anthropic"], capabilities: { loopback: true } };
const TASK = { id: "cartpole_balance", goal: "Keep the pole up.", difficulty: "easy", builtin: true };
// ready: what the page shows only when the session was read. readOnly: its text without an API.
const PAGES = [
  { hash: "#/new", ready: (p) => p.locator("#newrun-form"), readOnly: "Starting a run needs robocoder serve. This page is read-only." },
  { hash: "#/start", ready: (p) => p.getByRole("button", { name: "Try a demo" }), readOnly: "The demo needs robocoder serve. This page is read-only." },
  { hash: "#/jobs", ready: (p) => p.getByRole("button", { name: "Refresh" }), readOnly: "Interactive actions on this page require robocoder serve." },
  { hash: "#/tasks", ready: (p) => p.getByRole("link", { name: "Run cartpole_balance" }), readOnly: "Interactive actions on this page require robocoder serve." },
  { hash: "#/tasks/new", ready: (p) => p.getByLabel("Goal"), readOnly: "Interactive actions on this page require robocoder serve." },
  { hash: "#/settings", ready: (p) => p.getByRole("link", { name: "Back to runs" }), readOnly: "Interactive actions on this page require robocoder serve." },
];
const FAIL = {
  "a 500": (r) => r.fulfill({ status: 500, json: { error: "<b>boom</b>" } }),
  "a dropped request": (r) => r.abort(),
};
const ok = (r) => r.fulfill({ json: SESSION });
const missing = (r) => r.fulfill({ status: 404, body: "" });

const retry = (page) => page.getByRole("button", { name: "Retry" });
const alert = (page) => page.locator("#app").getByRole("alert").filter({ visible: true });
const h1 = (page) => page.locator("#app h1");
const noSideScroll = async (page) => expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);

// A fake API on the static server; `api.session` answers GET /api/session.
async function fakeApi(page, session) {
  const api = { session, asked: 0, errs: [] };
  page.on("pageerror", (e) => api.errs.push(String(e)));
  await page.route("**/api/session", (r) => { api.asked += 1; return api.session(r); });
  await page.route("**/api/runs", (r) => r.fulfill({ json: { runs: [] } }));
  await page.route("**/api/tasks", (r) => r.fulfill({ json: { tasks: [TASK] } }));
  return api;
}

for (const viewport of [{ width: 1440, height: 900 }, { width: 390, height: 844 }]) {
  test.describe(`${viewport.width}px`, () => {
    test.use({ viewport });
    for (const { hash, ready, readOnly } of PAGES) {
      for (const [what, fail] of Object.entries(FAIL)) {
        test(`${hash}: ${what} offers Retry, which asks again and shows the page (keyboard only)`, async ({ page }) => {
          const api = await fakeApi(page, fail);
          await page.goto(at(hash));
          await expect(alert(page)).toContainText("robocoder serve did not answer");
          await expect(page.locator("#app")).not.toContainText(/read-only|require robocoder serve|needs robocoder serve|boom/);
          await expect(h1(page)).toHaveCount(1);
          await expect(h1(page)).toBeFocused();
          await expect(page.locator("#app .btn.primary")).toHaveCount(1);
          await noSideScroll(page);

          // It still fails: the message comes back, and focus stays on the button.
          for (let i = 0; i < 6 && !(await retry(page).evaluate((n) => n === document.activeElement)); i++) await page.keyboard.press("Tab");
          await expect(retry(page)).toBeFocused();
          await expect(retry(page)).toBeInViewport({ ratio: 1 });
          await page.keyboard.press("Enter");
          await expect.poll(() => api.asked).toBe(2);
          await expect(alert(page)).toContainText("robocoder serve did not answer");
          await expect(retry(page)).toBeFocused();

          // It works again: the page shows, and focus moves to its heading.
          api.session = ok;
          await page.keyboard.press("Enter");
          await expect(retry(page)).toHaveCount(0);
          await expect(ready(page)).toBeVisible();
          await expect(alert(page)).toHaveCount(0);
          await expect(h1(page)).toHaveCount(1);
          await expect(h1(page)).toBeFocused();
          await expect(h1(page)).toHaveClass(/kbd-focus/);
          expect(api.asked).toBe(3);
          await noSideScroll(page);
          expect(api.errs).toEqual([]);
        });
      }

      test(`${hash}: a 404 keeps the read-only text, with nothing to retry`, async ({ page }) => {
        const api = await fakeApi(page, missing);
        await page.goto(at(hash));
        await expect(page.locator("#app")).toContainText(readOnly);
        await expect(retry(page)).toHaveCount(0);
        await expect(page.locator("#app")).not.toContainText("did not answer");
        expect(api.errs).toEqual([]);
      });
    }
  });
}

test("a retry that gets a 404 shows the read-only text", async ({ page }) => {
  const api = await fakeApi(page, FAIL["a 500"]);
  await page.goto(at("#/jobs"));
  await expect(retry(page)).toBeVisible();
  api.session = missing;
  await retry(page).click();
  await expect(page.locator("#app")).toContainText("Interactive actions on this page require robocoder serve.");
  await expect(retry(page)).toHaveCount(0);
  await expect(h1(page)).toBeFocused();
  await expect(h1(page)).not.toHaveClass(/kbd-focus/); // a mouse click: no ring
});

test("a 200 that is not a session offers Retry too", async ({ page }) => {
  await fakeApi(page, (r) => r.fulfill({ body: "<!doctype html>" }));
  await page.goto(at("#/new"));
  await expect(alert(page)).toContainText("robocoder serve did not answer");
  await expect(retry(page)).toBeVisible();
});

test("one request per retry, and a late answer does not overwrite the page the user moved to", async ({ page }) => {
  const api = await fakeApi(page, FAIL["a 500"]);
  await page.goto(at("#/new"));
  await expect(retry(page)).toBeVisible();
  let release;
  const held = new Promise((r) => { release = r; });
  api.session = async (r) => { await held; await ok(r); };
  await retry(page).click();
  await retry(page).click();
  await expect(alert(page)).toHaveText("Trying again…");
  await expect.poll(() => api.asked).toBe(2);
  await page.locator("#nav-leaderboard").click();
  await expect(h1(page)).toHaveText(/Leaderboard/);
  const answered = page.waitForResponse("**/api/session");
  release();
  await answered;
  await page.waitForTimeout(100);
  expect(api.asked).toBe(2);
  await expect(h1(page)).toHaveText(/Leaderboard/);
  await expect(page.locator("#newrun")).toHaveCount(0);
  expect(api.errs).toEqual([]);
});

test("a server that never answers offers Retry, also when the retry gets no answer", async ({ page }) => {
  await page.addInitScript(() => {
    const timeout = AbortSignal.timeout.bind(AbortSignal);
    AbortSignal.timeout = (ms) => timeout(ms / 20); // no need to wait the full time here
  });
  const api = await fakeApi(page, () => {});
  await page.goto(at("#/new"));
  await expect(alert(page)).toContainText("robocoder serve did not answer");
  await retry(page).click();
  await expect.poll(() => api.asked).toBe(2);
  await expect(alert(page)).toContainText("robocoder serve did not answer");
  api.session = ok;
  await retry(page).click();
  await expect(page.locator("#newrun-form")).toBeVisible();
  expect(api.errs).toEqual([]);
});

test("a first request that fails late does not overwrite the page the user moved to", async ({ page }) => {
  let release;
  const held = new Promise((r) => { release = r; });
  const api = await fakeApi(page, async (r) => { await held; await FAIL["a 500"](r); });
  await page.goto(at("#/new"));
  await expect.poll(() => api.asked).toBe(1);
  await page.locator("#nav-leaderboard").click();
  await expect(h1(page)).toHaveText(/Leaderboard/);
  const answered = page.waitForResponse("**/api/session");
  release();
  await answered;
  await page.waitForTimeout(100);
  await expect(h1(page)).toHaveText(/Leaderboard/);
  await expect(retry(page)).toHaveCount(0);
  expect(api.errs).toEqual([]);
});

test("focus that moved to another control during a retry stays there", async ({ page }) => {
  const api = await fakeApi(page, FAIL["a 500"]);
  await page.goto(at("#/jobs"));
  let release;
  const held = new Promise((r) => { release = r; });
  await expect(retry(page)).toBeVisible();
  api.session = async (r) => { await held; await ok(r); };
  await retry(page).click();
  await page.keyboard.press("Tab");
  const newRun = page.locator("#app").getByRole("link", { name: "New run" });
  await expect(newRun).toBeFocused();
  release();
  await expect(page.getByRole("button", { name: "Refresh" })).toBeVisible();
  await expect(newRun).toBeFocused();
});

test("export: a 500 says that the server did not answer, and the button works again", async ({ page }) => {
  const api = await fakeApi(page, FAIL["a 500"]);
  await page.route("**/api/export/lerobot", (r) => r.fulfill({ body: "zip", headers: { "Content-Disposition": 'attachment; filename="x.zip"' } }));
  await page.route("**/web/fixtures/workbench.json", async (r) => {
    const data = await (await r.fetch()).json();
    const runs = Array.isArray(data) ? data : data.runs;
    Object.assign(runs.find((x) => x.run_id === "wb-claude-arm"), { task: "so101_reach" });
    await r.fulfill({ json: data });
  });
  await page.goto(at("#/details/run/wb-claude-arm"));
  const button = page.locator("#export-lerobot");
  const status = page.locator("#export-lerobot-status");
  await button.click();
  await expect(status).toContainText("Export failed: robocoder serve did not answer");
  await expect(status).not.toContainText("read-only");
  api.session = ok;
  await button.click();
  await expect(status).toContainText("Downloaded x.zip");
});

// The page itself fails while it is built from a reply that was read: String() throws on this value.
const NO_TEXT = { toString: null, valueOf: null };
const broken = (page) => page.locator("#app").getByRole("alert").filter({ hasText: "Could not render" });

for (const hash of ["#/new", "#/start"]) {
  for (const first of ["the first load", "a retry"]) {
    test(`${hash}: an error while the page is built after ${first} is shown`, async ({ page }) => {
      const bad = (r) => r.fulfill({ json: { ...SESSION, tasks: [NO_TEXT] } });
      const api = await fakeApi(page, first === "a retry" ? FAIL["a 500"] : bad);
      await page.goto(at(hash));
      if (first === "a retry") {
        await expect(retry(page)).toBeVisible();
        api.session = bad;
        await retry(page).click();
      }
      await expect(broken(page)).toBeVisible();
      await expect(page.locator("#app")).not.toContainText(/did not answer|Trying again/);
      await expect(retry(page)).toHaveCount(0);
      await expect(h1(page)).toHaveCount(1);
      await expect(h1(page)).toBeFocused();
      expect(api.errs).toEqual([]);
    });
  }
}

test("#/tasks: an error while the list is built is shown", async ({ page }) => {
  const api = await fakeApi(page, ok);
  await page.route("**/api/tasks", (r) => r.fulfill({ json: { tasks: [{ ...TASK, difficulty: NO_TEXT }] } }));
  await page.goto(at("#/leaderboard"));
  await expect(h1(page)).toHaveText(/Leaderboard/);
  await page.locator("#nav-tasks").press("Enter");
  await expect(broken(page)).toBeVisible();
  await expect(h1(page)).toBeFocused();
  await expect(h1(page)).toHaveClass(/kbd-focus/); // the heading that it replaces had the ring
  expect(api.errs).toEqual([]);
});

// The list of #/tasks is held back until focus is where the user put it, then building it fails.
for (const [who, focusLink, ring] of [
  ["the keyboard put focus on a control: the new heading shows the ring", (page) => page.keyboard.press("Tab"), true],
  ["the mouse put focus on a control: no ring", (page, link) => link.click({ modifiers: ["ControlOrMeta"] }), false],
  ["focus is still on the heading from the page load: no ring", null, false],
]) {
  test(`#/tasks: an error while the list is built, when ${who}`, async ({ page }) => {
    const api = await fakeApi(page, ok);
    let release;
    const held = new Promise((r) => { release = r; });
    await page.route("**/api/tasks", async (r) => { await held; await r.fulfill({ json: { tasks: [{ ...TASK, difficulty: NO_TEXT }] } }); });
    await page.goto(at("#/tasks"));
    await expect(h1(page)).toBeFocused();
    if (focusLink) {
      const link = page.locator("#app").getByRole("link", { name: "Create a task" });
      await focusLink(page, link);
      await expect(link).toBeFocused();
    }
    release();
    await expect(broken(page)).toBeVisible();
    await expect(h1(page)).toHaveText("This page could not be shown");
    await expect(h1(page)).toBeFocused();
    await expect(h1(page)).toHaveCSS("outline-style", ring ? "solid" : "none");
    expect(api.errs).toEqual([]);
  });
}
