// The Preview step of the task builder (#/tasks/new), docs/TASKGEN.md section 5.
import { test, expect } from "@playwright/test";
import { spawn } from "node:child_process";
import { resolve } from "node:path";

const python = process.env.ROBOCODER_PYTHON || "python3";
const repo = resolve(import.meta.dirname, "..", "..");
const at = (hash) => `/web/index.html?data=${encodeURIComponent("/web/fixtures/workbench.json")}${hash}`;
const SESSION = { csrf: "tok", tasks: ["arm_reach"], providers: [], capabilities: { loopback: true } };
const TOKEN = "ab".repeat(24);
const PNG = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==", "base64");
const XSS = `<img src=x onerror="window.pwned=1"><b>bold</b>`;
const reached = (tol, at = "target") => ({ op: "reached", subject: "ee", at, tol });
const SPEC = {
  rig: "arm_reach", goal: "reach", target: [0.5, 0, 0.3], tolerance: 0.05, time_limit: 10,
  check: { op: "all", terms: [{ op: "held_for", seconds: 0.5, term: reached(0.05) }, reached(0.2, [0.1, 0.4])] },
};
const answer = (spec, n) => ({ valid: true, english: `Version ${n}.`, spec_hash: String(n).repeat(64), task_id: `custom_${String(n).repeat(12)}`, spec });
const answer3 = { ...answer(SPEC, 3), source: "keywords", notes: [] };
const DRAFT = { ...answer(SPEC, 1), source: "keywords", notes: ["from the text"] };
const shown = (spec, n, over) => ({ json: { ...answer(spec, n), gate: { seeds: 5, passed_zero: 0 }, token: TOKEN, ...over } });
test.use({ actionTimeout: 10000 });

const step = (page) => page.locator("#task-preview");
const button = (page, name) => page.getByRole("button", { name, exact: true });
const picture = (page) => step(page).locator(".task-picture > img");
const src = (name) => new RegExp(`/api/spec/preview/${TOKEN}/${name}$`);
// A fake API on the static server, with a drafted task on the page. Tests replace `preview`.
async function drafted(page, over = {}) {
  const api = { posts: [], errs: [], session: SESSION, draft: DRAFT, files: () => ({ body: PNG, contentType: "image/png" }),
    preview: (body) => shown(body.spec, 2), ...over };
  page.on("console", (m) => { if (m.type() === "error") api.errs.push(m.text()); });
  page.on("pageerror", (e) => api.errs.push(String(e)));
  await page.route("**/api/session", (r) => r.fulfill({ json: api.session }));
  await page.route("**/api/menagerie", (r) => r.fulfill({ json: { robots: [] } }));
  await page.route("**/api/spec/preview/**", (r) => r.fulfill(api.files()));
  for (const [name, reply] of [["draft", () => ({ json: api.draft })], ["preview", (b) => api.preview(b)], ["approve", (b) => ({ json: { task_id: "custom_saved", spec_hash: b.confirmed_spec_hash } })]]) {
    await page.route(`**/api/spec/${name}`, async (r) => {
      const body = r.request().postDataJSON();
      api.posts.push({ name, body, csrf: r.request().headers()["x-csrf-token"] });
      await r.fulfill(await reply(body)).catch(() => {}); // the page may have stopped it
    });
  }
  await page.goto(at("#/tasks/new"));
  await page.getByLabel("Goal").fill("reach out");
  await button(page, "Draft task").click();
  await expect(step(page).locator("h2")).toBeFocused();
  return api;
}

for (const viewport of [{ width: 1440, height: 900 }, { width: 390, height: 844 }]) {
  test.describe(`${viewport.width}px`, () => {
    test.use({ viewport });

    test("keyboard only: edit, preview the moving scene, pause it, then Confirm saves the previewed spec", async ({ page }) => {
      const api = await drafted(page);
      await expect(page.getByLabel("Tolerance (m)")).toHaveValue("0.05");
      await page.getByLabel("Tolerance (m)").focus();
      await page.keyboard.press("ControlOrMeta+a");
      await page.keyboard.type("0.08");
      await page.keyboard.press("Tab");
      await expect(page.getByLabel("Time limit (s)")).toBeFocused();
      await page.keyboard.press("ControlOrMeta+a");
      await page.keyboard.type("6");
      await page.keyboard.press("Tab");
      await expect(button(page, "Preview")).toBeFocused();
      await page.keyboard.press("Enter");

      await expect(step(page).locator("h2")).toHaveText("Preview of the task");
      await expect(step(page).locator("h2")).toBeFocused();
      const sent = { ...SPEC, tolerance: 0.08, time_limit: 6, check: { op: "all", terms: [{ op: "held_for", seconds: 0.5, term: reached(0.08) }, reached(0.2, [0.1, 0.4])] } };
      expect(api.posts[1]).toEqual({ name: "preview", body: { spec: sent }, csrf: "tok" });
      await expect(step(page)).toContainText("Version 2.");
      await expect(step(page)).toContainText("2".repeat(64));
      await expect(step(page)).toContainText("reach out");
      await expect(step(page)).toContainText("fails on 5 of 5 seeds");
      await expect(page.getByLabel("Tolerance (m)")).toHaveValue("0.08");
      await expect(page.getByLabel("Time limit (s)")).toHaveValue("6");
      await expect(picture(page)).toHaveAttribute("src", src("do_nothing.gif"));
      await expect(picture(page)).toHaveAttribute("alt", /\w/);
      await page.keyboard.press("Tab");
      await expect(button(page, "Pause")).toBeFocused();
      await page.keyboard.press("Enter");
      await expect(picture(page)).toHaveAttribute("src", src("still.png"));
      await expect(button(page, "Play")).toBeFocused();
      expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
      await button(page, "Confirm").focus();
      await page.keyboard.press("Enter");
      await expect(page.locator("#task-confirmed h2")).toHaveText("Task saved");
      expect(api.posts[2].body).toEqual({ spec: sent, confirmed_spec_hash: "2".repeat(64) });
      expect(api.errs).toEqual([]);
    });

    test("Stop, by keyboard: a stopped draft or preview is announced, its late answer is not shown, and the builder still works", async ({ page }) => {
      const api = await drafted(page);
      const status = page.locator("[data-route=tasks-new] .task-column > [role=status]");
      let answer;
      const late = () => new Promise((ok) => { answer = ok; });
      const asked = () => expect.poll(() => typeof answer).toBe("function"); // the request is in flight
      await expect(button(page, "Stop")).toHaveCount(0); // only while there is something to stop

      api.preview = async (b) => { await late(); return shown(b.spec, 7); }; // the test below on a real server checks that the connection is closed
      await page.getByLabel("Tolerance (m)").fill("0.08");
      await button(page, "Preview").focus();
      await page.keyboard.press("Enter");
      await expect(status).toHaveText("Drawing the preview…");
      await asked();
      await page.keyboard.press("Tab");
      await expect(button(page, "Stop")).toBeFocused();
      expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
      if (process.env.SHOT) await page.screenshot({ path: `${process.env.SHOT}-stop-${viewport.width}.png`, fullPage: true });
      await page.keyboard.press("Enter");
      await expect(status).toHaveText("Preview stopped. The task below is the last checked one.");
      await expect(button(page, "Stop")).toHaveCount(0);
      await expect(button(page, "Preview")).toBeFocused();
      answer();
      answer = null;
      await expect(step(page)).toContainText("Version 1.");
      await expect(page.getByLabel("Tolerance (m)")).toHaveValue("0.08");
      await button(page, "Confirm").click(); // the stopped values were never checked
      await expect(page.getByRole("alert")).toContainText("Preview the task again");
      api.preview = (b) => shown(b.spec, 2);
      await button(page, "Preview").click();
      await expect(step(page)).toContainText("Version 2.");
      await expect(status).toHaveText("");

      await page.route("**/api/spec/draft", async (r) => { await late(); await r.fulfill({ json: { ...DRAFT, english: "Too late." } }).catch(() => {}); });
      await button(page, "Draft task").focus();
      await page.keyboard.press("Enter");
      await expect(status).toHaveText("Drafting the task…");
      await asked();
      await page.keyboard.press("Tab");
      await expect(button(page, "Stop")).toBeFocused();
      await page.keyboard.press("Enter");
      await expect(status).toHaveText("Draft stopped. Nothing was saved.");
      await expect(button(page, "Draft task")).toBeFocused();
      answer();
      await page.unroute("**/api/spec/draft");
      await page.route("**/api/spec/draft", (r) => r.fulfill({ json: answer3 }));
      await expect(step(page)).toBeHidden();
      await expect(page.getByRole("alert")).toBeHidden();
      await button(page, "Draft task").click();
      await expect(step(page)).toContainText("Version 3.");
      expect(api.posts.map((p) => p.name)).toEqual(["draft", "preview", "preview"]); // nothing was approved
    });
  });
}

test.describe("reduced motion", () => {
  test.use({ reducedMotion: "reduce", viewport: { width: 390, height: 844 } });
  test("nothing moves by itself: the still, and the frames on request", async ({ page }) => {
    const api = await drafted(page);
    const asked = [];
    page.on("request", (r) => { if (r.url().includes(TOKEN)) asked.push(r.url().split("/").pop()); });
    await button(page, "Preview").click();
    await expect(picture(page)).toHaveAttribute("src", src("still.png"));
    const frames = step(page).locator("details img");
    await expect(frames).toBeHidden();
    await step(page).getByText("Show frames").click();
    await expect(frames).toBeVisible();
    await expect(frames).toHaveAttribute("src", src("contact_sheet.png"));
    expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
    expect(asked).not.toContain("do_nothing.gif");
    expect(api.errs).toEqual([]);
  });
});

test("values that were not previewed cannot be confirmed or downloaded", async ({ page }) => {
  const api = await drafted(page);
  await page.getByLabel("Time limit (s)").fill("4");
  await button(page, "Confirm").click();
  await expect(page.getByRole("alert")).toContainText("Preview the task again");
  await expect(page.getByLabel("Time limit (s)")).toHaveAttribute("aria-invalid", "true");
  expect(api.posts.map((p) => p.name)).toEqual(["draft"]);
  await page.getByLabel("Time limit (s)").fill("10"); // back to what was drafted
  await button(page, "Confirm").click();
  await expect(page.locator("#task-confirmed h2")).toHaveText("Task saved");
  expect(api.posts[1].body).toEqual({ spec: SPEC, confirmed_spec_hash: "1".repeat(64) });
});

test("an empty value sends nothing; a refused one shows the reason and keeps the fields and the draft", async ({ page }) => {
  const api = await drafted(page, { preview: () => ({ status: 400, json: { valid: false, error: "tolerance 9.0 out of range [0.01, 0.2] m" } }) });
  await page.getByLabel("Tolerance (m)").fill("");
  await button(page, "Preview").click();
  await expect(page.getByRole("alert")).toContainText("Enter a tolerance");
  expect(api.posts).toHaveLength(1);
  await page.getByLabel("Tolerance (m)").fill("9");
  await button(page, "Preview").click();
  await expect(page.getByRole("alert")).toContainText("out of range [0.01, 0.2] m");
  await expect(page.getByRole("alert")).toBeFocused();
  await expect(page.getByLabel("Tolerance (m)")).toHaveValue("9");
  await expect(step(page)).toContainText("Version 1.");
});

test("no pictures: the reason is text, a strange token is not used, and lost files say what to do", async ({ page }) => {
  const api = await drafted(page, { preview: (b) => shown(b.spec, 2, { english: XSS, token: null, preview_error: XSS }) });
  await button(page, "Preview").click();
  await expect(step(page).locator(".task-picture")).toHaveText(XSS);
  await expect(button(page, "Confirm")).toBeVisible();
  api.preview = (b) => shown(b.spec, 3, { token: "../../evil" });
  await button(page, "Preview").click();
  await expect(step(page)).toContainText("Version 3.");
  await expect(step(page).locator("img")).toHaveCount(0);
  api.preview = (b) => shown(b.spec, 4);
  api.files = () => ({ status: 404, json: { error: "not found" } });
  await button(page, "Preview").click();
  await expect(step(page).locator(".task-picture")).toContainText("Press Preview");
  expect(await page.evaluate(() => window.pwned)).toBeUndefined();
  await expect(page.locator("#app b")).toHaveCount(0);
});

test("pictures that are gone when Pause is pressed: the message takes the focus and is a status", async ({ page }) => {
  const api = await drafted(page);
  await button(page, "Preview").click();
  await expect(picture(page)).toBeVisible();
  await expect.poll(() => step(page).locator("img").evaluateAll((all) => all.every((i) => i.complete && i.naturalWidth > 0))).toBe(true);
  api.files = () => ({ status: 404, json: { error: "not found" } }); // the server keeps 16 previews
  await button(page, "Pause").focus();
  await page.keyboard.press("Enter");
  const message = step(page).getByRole("status");
  await expect(message).toContainText("Press Preview");
  await expect(message).toBeFocused();
  await expect(step(page).locator("img, .task-picture button")).toHaveCount(0);
});

test("a goal without a tolerance (stand) has only the time limit; preview works where saving is off", async ({ page }) => {
  const { tolerance, ...stand } = { ...SPEC, goal: "stand", check: { op: "held_for", seconds: 3, term: { op: "upright", subject: "base", max_tilt_rad: 0.5 } } };
  const api = await drafted(page, { draft: { ...DRAFT, spec: stand }, session: { ...SESSION, capabilities: { loopback: false } } });
  await expect(page.getByLabel("Tolerance (m)")).toHaveCount(0);
  await page.getByLabel("Time limit (s)").fill("8");
  await button(page, "Download spec").click();
  await expect(page.getByRole("alert")).toContainText("Preview the task again");
  await button(page, "Preview").click();
  await expect(picture(page)).toBeVisible();
  expect(api.posts[1].body).toEqual({ spec: { ...stand, time_limit: 8 } });
  await expect(button(page, "Confirm")).toHaveCount(0);
  await expect(step(page)).toContainText(`--spec spec_${"2".repeat(12)}.json`);
});

test("Stop on the page while the request waits for the session: nothing is sent", async ({ page }) => {
  const api = await drafted(page);
  let answer;
  await page.route("**/api/session", async (r) => { await new Promise((ok) => { answer = ok; }); await r.fulfill({ json: SESSION }); });
  await button(page, "Preview").click();
  await expect.poll(() => typeof answer).toBe("function");
  await button(page, "Stop").click();
  await expect(button(page, "Preview")).toBeFocused();
  const session = page.waitForResponse("**/api/session");
  answer();
  await session;
  await page.evaluate(() => new Promise((ok) => setTimeout(ok, 100)));
  expect(api.posts.map((p) => p.name)).toEqual(["draft"]);
  await expect(page.getByRole("alert")).toBeHidden();
});

test("robocoder serve: Stop ends the drawing on the server, and the next preview is drawn at once", async ({ page }) => {
  test.setTimeout(120000);
  // The first preview takes a second per frame, about 25 s; `frame` in the output is one of them.
  const script = `
import sys, tempfile, time
from pathlib import Path
from robocoder import specpreview
from robocoder.serve import make_server
sys.stderr = sys.stdout
real, slow = specpreview.render.draw_frames, [True]
def draw(model, snaps, indices):
    def each():
        for i in indices:
            print("frame", flush=True)
            time.sleep(1)
            yield i
    return real(model, snaps, each() if slow and slow.pop() else indices)
specpreview.render.draw_frames = draw
with tempfile.TemporaryDirectory() as d:
    (Path(d) / "web").symlink_to(Path("web").resolve())
    s = make_server(root=Path(d), port=0)
    print(f"http://127.0.0.1:{s.server_address[1]}", flush=True)
    s.serve_forever(poll_interval=0.05)
`;
  const proc = spawn(python, ["-u", "-c", script], { cwd: repo, env: { ...process.env, PYTHONPATH: repo }, stdio: ["ignore", "pipe", "ignore"] });
  let out = "";
  try {
    const origin = await new Promise((ok, fail) => {
      proc.on("exit", (c) => fail(new Error(`serve exited ${c}`)));
      proc.stdout.on("data", (d) => { out += d; const m = out.match(/http:\/\/127\.0\.0\.1:\d+/); if (m) ok(m[0]); });
    });
    await page.goto(origin + at("#/tasks/new"));
    await page.getByLabel("Goal").fill("reach high");
    await button(page, "Draft task").click();
    await expect(button(page, "Preview")).toBeVisible({ timeout: 45000 });
    await button(page, "Preview").click();
    await expect.poll(() => out, { timeout: 45000 }).toContain("frame");
    await button(page, "Stop").click();
    await expect.poll(() => out, { timeout: 15000 }).toContain("serve POST /api/spec/preview stopped");
    expect(out.match(/frame/g).length).toBeLessThan(15);
    await button(page, "Preview").click();
    await expect.poll(() => picture(page).evaluate((i) => i.naturalWidth), { timeout: 60000 }).toBe(320);
  } finally {
    proc.kill();
  }
});

test("robocoder serve draws the edited task, and Confirm saves that one", async ({ page }) => {
  test.setTimeout(120000);
  const script = `
import tempfile
from pathlib import Path
from robocoder.serve import make_server
with tempfile.TemporaryDirectory() as d:
    (Path(d) / "web").symlink_to(Path("web").resolve())
    s = make_server(root=Path(d), port=0)
    print(f"http://127.0.0.1:{s.server_address[1]}", flush=True)
    s.serve_forever(poll_interval=0.05)
`;
  const proc = spawn(python, ["-c", script], { cwd: repo, env: { ...process.env, PYTHONPATH: repo }, stdio: ["ignore", "pipe", "ignore"] });
  try {
    const origin = await new Promise((ok, fail) => {
      proc.on("exit", (c) => fail(new Error(`serve exited ${c}`)));
      proc.stdout.on("data", (d) => { const m = String(d).match(/http:\/\/127\.0\.0\.1:\d+/); if (m) ok(m[0]); });
    });
    await page.goto(origin + at("#/tasks/new"));
    await page.getByLabel("Goal").fill("push the block to (0.1, 0.2) within 4 cm in 8 seconds");
    await button(page, "Draft task").click();
    await expect(step(page)).toContainText("within 0.04 m", { timeout: 45000 });
    await page.getByLabel("Tolerance (m)").fill("0.06");
    await button(page, "Preview").click();
    await expect(step(page)).toContainText("Push the block to within 0.06 m of the point (0.1, 0.2) m on the table, within 8 seconds.", { timeout: 60000 });
    await expect.poll(() => picture(page).evaluate((i) => i.naturalWidth)).toBe(320);
    const hash = (await step(page).textContent()).match(/[0-9a-f]{64}/)[0];
    if (process.env.SHOT) await page.screenshot({ path: process.env.SHOT, fullPage: true });
    await button(page, "Confirm").click();
    await expect(page.locator("#task-confirmed")).toContainText(`custom_${hash.slice(0, 12)}`, { timeout: 45000 });
  } finally {
    proc.kill();
  }
});
