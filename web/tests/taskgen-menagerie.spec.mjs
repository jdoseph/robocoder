// Robot cards, explicit download and license footer of the task builder (#/tasks/new), docs/TASKGEN.md section 5. Never the network.
import { test, expect } from "@playwright/test";
import { spawn } from "node:child_process";
import { resolve } from "node:path";

const python = process.env.ROBOCODER_PYTHON || "python3";
const repo = resolve(import.meta.dirname, "..", "..");
const at = (hash) => `/web/index.html?data=${encodeURIComponent("/web/fixtures/workbench.json")}${hash}`;
const SESSION = { csrf: "tok", tasks: ["arm_reach"], providers: [], capabilities: { loopback: true } };
const XSS = `<img src=x onerror="window.pwned=1"><b>bold</b>`;
const license = (id) => `https://github.com/google-deepmind/mujoco_menagerie/blob/${"c".repeat(40)}/${id}/LICENSE`;
const robot = (robot_id, display_name, category, dof, spdx, attribution, download_bytes, cached = false) =>
  ({ robot_id, rig: `menagerie:${robot_id}`, display_name, category, dof, license: spdx, attribution, license_url: license(robot_id), download_bytes, cached });
const GO2 = robot("unitree_go2", "Unitree Go2", "quadruped", 12, "BSD-3-Clause", "Unitree Robotics", 2742884);
const X2 = robot("skydio_x2", "Skydio X2", "drone", 4, "Apache-2.0", "Skydio", 350368, true);
const spec = (rig) => ({ rig, goal: "move_to", target: [1, 0, 0.3], tolerance: 0.2, time_limit: 4 });
const answer = (rig, n) => ({ valid: true, english: `Version ${n}.`, spec_hash: String(n).repeat(64), task_id: `custom_${String(n).repeat(12)}`, spec: spec(rig) });
test.use({ actionTimeout: 10000 });

const button = (page, name) => page.getByRole("button", { name, exact: true });
const radio = (page, name) => page.getByRole("radio", { name, exact: true });
const card = (page, name) => page.locator(".robot-card").filter({ has: radio(page, name) });
const step = (page) => page.locator("#task-preview");
const creditOf = (r) => `${r.display_name} by ${r.attribution}, license ${r.license}`; // the same line everywhere
const noSideScroll = async (page) => expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);

// A link that opens a new tab says so in its accessible name, and shows only `text`: the hint takes no room.
async function saysNewTab(link, text) {
  await expect(link).toHaveAttribute("target", "_blank");
  await expect(link).toHaveAccessibleName(`${text} (opens in a new tab)`);
  const hint = link.locator(".visually-hidden");
  await expect(hint).toHaveText("(opens in a new tab)");
  const box = await hint.evaluate((n) => { const s = getComputedStyle(n), r = n.getBoundingClientRect(); return { w: r.width, h: r.height, position: s.position, clip: s.clipPath }; });
  expect(box).toEqual({ w: 1, h: 1, position: "absolute", clip: "inset(50%)" });
}

// A fake API on the static server. `calls` holds every POST; tests replace `list` and `fetch`.
async function open(page, over = {}) {
  const api = { calls: [], errs: [], session: SESSION, list: { json: { robots: [GO2, X2] } },
    fetch: (id) => ({ json: { robot_id: id, cached: true, sha256: "0".repeat(64), bytes: 1 } }), ...over };
  page.on("console", (m) => { if (m.type() === "error") api.errs.push(m.text()); });
  page.on("pageerror", (e) => api.errs.push(String(e)));
  page.on("request", (r) => { if (r.method() === "POST") api.calls.push({ path: new URL(r.url()).pathname, body: r.postDataJSON(), csrf: r.headers()["x-csrf-token"] }); });
  await page.route("**/api/session", (r) => r.fulfill({ json: api.session }));
  await page.route("**/api/menagerie", (r) => r.fulfill(api.list));
  await page.route("**/api/menagerie/*/fetch", async (r) => r.fulfill(await api.fetch(new URL(r.request().url()).pathname.split("/")[3])));
  await page.route("**/api/spec/draft", (r) => r.fulfill({ json: { ...answer(r.request().postDataJSON().rig || "arm_reach", 1), source: "keywords", notes: [] } }));
  await page.route("**/api/spec/approve", (r) => r.fulfill({ json: { task_id: "custom_saved", spec_hash: r.request().postDataJSON().confirmed_spec_hash } }));
  await page.route("**/api/spec/preview", (r) => r.fulfill({ json: { ...answer(r.request().postDataJSON().spec.rig, 2), gate: { seeds: 5, passed_zero: 0 }, token: null, preview_error: "no pictures" } }));
  await page.goto(at("#/tasks/new"));
  await expect(page.getByRole("group", { name: "Robot" })).toBeVisible();
  return api;
}
const paths = (api) => api.calls.map((c) => c.path);

for (const width of [1440, 390, 320]) {
  test(`${width}px, keyboard only: a card says what the robot is; Download is asked for, then the robot is drafted and credited`, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    const api = await open(page);
    await expect(page.getByRole("radio")).toHaveCount(5); // from the goal, two built-in rigs, two Menagerie robots
    await expect(radio(page, "Choose for me")).toBeChecked();
    await expect(card(page, "arm_reach")).toContainText("2 DoF");
    await expect(card(page, "arm_reach")).toContainText("Built in");
    const go2 = card(page, "Unitree Go2");
    for (const fact of ["Quadruped", "12 DoF", "BSD-3-Clause", "Unitree Robotics", "Not downloaded"]) await expect(go2).toContainText(fact);
    await expect(go2.getByRole("link")).toHaveAttribute("href", GO2.license_url);
    await expect(go2.getByRole("link")).toHaveAttribute("rel", /noopener/);
    await saysNewTab(go2.getByRole("link"), "Unitree Go2 by Unitree Robotics, license BSD-3-Clause");
    await expect(card(page, "Skydio X2")).toContainText("Cached");
    await expect(card(page, "Skydio X2").getByRole("button")).toHaveCount(0);
    await noSideScroll(page);

    await page.getByLabel("Goal").fill("walk to (1, 0)");
    await page.keyboard.press("Tab");
    await expect(radio(page, "Choose for me")).toBeFocused();
    for (let i = 0; i < 3; i++) await page.keyboard.press("ArrowDown");
    await expect(radio(page, "Unitree Go2")).toBeChecked();
    await page.getByLabel("Goal").press("Enter"); // a new line in the text, not a draft
    await button(page, "Draft task").focus();
    await page.keyboard.press("Enter");
    await expect(page.getByRole("alert")).toContainText("Unitree Go2 is not downloaded");
    await expect(radio(page, "Unitree Go2")).toHaveAttribute("aria-invalid", "true");
    expect(api.calls).toEqual([]); // neither the page, nor the choice, nor the draft downloads

    let release;
    const held = new Promise((r) => { release = r; });
    const reply = api.fetch;
    api.fetch = async (id) => { await held; return reply(id); };
    await radio(page, "Unitree Go2").focus();
    await page.keyboard.press("Tab"); // the license link
    await page.keyboard.press("Tab");
    await expect(go2.getByRole("button")).toBeFocused();
    await expect(go2.getByRole("button")).toHaveText("Download 2.7 MB");
    await expect(go2.getByRole("button")).toHaveAccessibleName("Download 2.7 MB, Unitree Go2");
    await page.keyboard.press("Enter");
    await expect(go2.locator("[aria-live]")).toHaveText("Downloading Unitree Go2 (2.7 MB)…");
    await page.keyboard.press("Enter"); // one download at a time
    await noSideScroll(page);
    release();
    await expect(go2.locator("[aria-live]")).toHaveText("Cached");
    await expect(go2.getByRole("button")).toHaveCount(0);
    await expect(radio(page, "Unitree Go2")).toBeFocused();
    expect(api.calls).toEqual([{ path: "/api/menagerie/unitree_go2/fetch", body: {}, csrf: "tok" }]);

    await button(page, "Draft task").click();
    await expect(step(page).locator("h2")).toBeFocused();
    expect(api.calls[1]).toMatchObject({ path: "/api/spec/draft", body: { rig: "menagerie:unitree_go2" } });
    const saved = page.locator("#task-confirmed");
    for (const [box, words, next] of [[step(page), "Version 1.", "Preview"], [step(page), "Version 2.", "Confirm"], [saved, "custom_saved"]]) {
      await expect(box).toContainText(words);
      const link = box.locator(".robot-credit").getByRole("link");
      await expect(link).toHaveAttribute("href", GO2.license_url);
      await expect(link).toHaveAttribute("rel", /noopener/);
      await saysNewTab(link, creditOf(GO2));
      await noSideScroll(page);
      if (next) await button(page, next).click();
    }
    await saved.locator("h2").focus();
    await page.keyboard.press("Tab");
    await expect(saved.locator(".robot-credit a")).toBeFocused();
    if (process.env.SHOT) await page.screenshot({ path: `${process.env.SHOT}-${width}.png`, fullPage: true });
    expect(api.errs).toEqual([]);
  });
}

test("--allow-non-loopback: a robot that is not cached cannot be selected or downloaded, the others can", async ({ page }) => {
  const api = await open(page, { session: { ...SESSION, capabilities: { loopback: false } } });
  await expect(radio(page, "Unitree Go2")).toBeDisabled();
  await expect(card(page, "Unitree Go2")).toContainText("this server does not download robots");
  await expect(page.getByRole("button", { name: /Download/ })).toHaveCount(0);
  await radio(page, "block_push").check();
  await radio(page, "Skydio X2").check();
  await page.getByLabel("Goal").fill("hover");
  await button(page, "Draft task").click();
  await expect(step(page).locator(".robot-credit")).toContainText("Skydio");
  expect(paths(api)).toEqual(["/api/spec/draft"]);
});

test("a download that fails says why on the card and can be tried again; a built-in robot has no credit line", async ({ page }) => {
  const api = await open(page, { fetch: () => ({ status: 502, json: { error: "Unitree Go2 could not be downloaded." } }) });
  const go2 = card(page, "Unitree Go2");
  await go2.getByRole("button").focus();
  await page.keyboard.press("Enter");
  await expect(go2.locator("[aria-live]")).toHaveText("Unitree Go2 could not be downloaded.");
  await expect(go2.getByRole("button")).toBeFocused();
  await expect(radio(page, "Choose for me")).toBeChecked();
  api.fetch = (id) => ({ json: { robot_id: id, cached: true } });
  await page.keyboard.press("Enter");
  await expect(go2.locator("[aria-live]")).toHaveText("Cached");
  await radio(page, "arm_reach").check();
  await page.getByLabel("Goal").fill("reach out");
  await button(page, "Draft task").click();
  await expect(step(page)).toContainText("Version 1.");
  await button(page, "Confirm").click();
  await expect(page.locator("#task-confirmed")).toContainText("custom_saved");
  await expect(page.locator("#task-preview .robot-credit, #task-confirmed .robot-credit")).toHaveCount(0);
});

test("a list that does not load leaves the built-in rigs", async ({ page }) => {
  for (const list of [{ status: 500, body: "" }, { json: { robots: "x" } }]) {
    await page.unrouteAll();
    await page.goto("about:blank");
    await open(page, { list });
    await expect(page.getByRole("group", { name: "Robot" })).toContainText("could not be loaded");
    await expect(page.getByRole("radio")).toHaveCount(3);
  }
});

test("server strings are text, and only a GitHub address becomes a link", async ({ page }) => {
  await open(page, { list: { json: { robots: [{ ...X2, display_name: XSS, category: XSS, dof: XSS, license: XSS, attribution: XSS, license_url: "javascript:alert(1)" }] } } });
  await expect(page.getByRole("radio")).toHaveCount(4); // the robot is there, or the last one is block_push
  await page.getByRole("radio").last().check();
  await page.getByLabel("Goal").fill("hover");
  await button(page, "Draft task").click();
  await expect(step(page).locator(".robot-credit")).toContainText(XSS);
  await expect(page.locator("#app")).not.toContainText("new tab"); // no link, no hint
  await expect(page.locator(".robot-card a, .robot-credit a, #app b, #app img[src=x]")).toHaveCount(0);
  expect(await page.evaluate(() => window.pwned)).toBeUndefined();
});

// #/tasks. The server sends the four credit facts of a robot with each saved task built on it.
const saved = (n, rig, robot = null) => ({ id: `custom_${String(n).repeat(12)}`, name: null, goal: `Goal ${n}.`, difficulty: "custom", rig, builtin: false, robot });
const facts = ({ display_name, license, attribution, license_url }) => ({ display_name, license, attribution, license_url });
const ARM = { id: "arm_reach", goal: "Reach a point.", difficulty: "easy", rig: "arm_reach", builtin: true };
const item = (page, id) => page.locator(`.task-list > li[data-task="${id}"]`);

for (const width of [1440, 390]) {
  test(`${width}px: a saved Menagerie task has the credit of its robot card, a built-in rig has none`, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    const api = await open(page);
    const cards = {};
    for (const r of [GO2, X2]) {
      const line = card(page, r.display_name).locator(".robot-credit");
      cards[r.robot_id] = { text: await line.textContent(), href: await line.getByRole("link").getAttribute("href"), name: await line.getByRole("link").textContent() };
    }
    const tasks = [ARM, saved(1, GO2.rig, facts(GO2)), saved(2, X2.rig, facts(X2)), saved(3, "arm_reach"), saved(4, "block_push")];
    await page.route("**/api/tasks", (r) => r.fulfill({ json: { tasks } }));
    await page.goto(at("#/tasks"));
    for (const [n, r] of [[1, GO2], [2, X2]]) {
      const li = item(page, tasks[n].id), want = cards[r.robot_id];
      const line = li.locator(".robot-credit");
      await expect(line).toBeVisible();
      expect(await line.textContent()).toBe(want.text);
      expect(want.text).toBe(`${creditOf(r)} (opens in a new tab)`);
      const link = li.getByRole("link", { name: want.name, exact: true });
      await expect(link).toHaveAttribute("href", want.href);
      await expect(link).toHaveAttribute("rel", /noopener/);
      await saysNewTab(link, creditOf(r));
      await link.focus();
      await page.keyboard.press("Tab"); // the link is a stop in the row, before its buttons
      await expect(li.getByRole("button", { name: /^Rename/ })).toBeFocused();
    }
    for (const t of [ARM, tasks[3], tasks[4]]) {
      await expect(item(page, t.id)).toBeVisible();
      await expect(item(page, t.id).locator(".robot-credit")).toHaveCount(0);
    }
    await noSideScroll(page);
    if (process.env.SHOT) await page.screenshot({ path: `${process.env.SHOT}-list-${width}.png`, fullPage: true });
    expect(api.errs).toEqual([]);
  });
}

test("the credit of a saved task is text, and only a GitHub address becomes a link", async ({ page }) => {
  await open(page);
  const bad = saved(1, X2.rig, { display_name: XSS, license: XSS, attribution: XSS, license_url: "javascript:alert(1)" });
  await page.route("**/api/tasks", (r) => r.fulfill({ json: { tasks: [bad] } }));
  await page.goto(at("#/tasks"));
  await expect(item(page, bad.id)).toContainText(`${XSS} by ${XSS}, license ${XSS}`);
  await expect(page.locator("#app .task-list a, #app .task-list b, #app img[src=x]")).toHaveCount(0);
  expect(await page.evaluate(() => window.pwned)).toBeUndefined();
});

test("robocoder serve lists the pinned robots, and nothing is downloaded until Download is pressed", async ({ page }) => {
  test.setTimeout(90000);
  // The transport answers with the wrong bytes, so the real check refuses them; `asked` in the output is a download.
  const script = `
import io, os, tempfile
from pathlib import Path
from robocoder import menagerie
def transport(url):
    print("asked", flush=True)
    return io.BytesIO(b"not the archive")
menagerie.MenagerieStore.__init__.__defaults__ = (transport,)
os.environ.pop("ROBOCODER_MENAGERIE_ROOT", None)
from robocoder.serve import make_server
with tempfile.TemporaryDirectory() as d:
    os.environ["ROBOCODER_MENAGERIE_CACHE"] = str(Path(d) / "cache")
    (Path(d) / "web").symlink_to(Path("web").resolve())
    s = make_server(root=Path(d), port=0)
    print(f"http://127.0.0.1:{s.server_address[1]}", flush=True)
    s.serve_forever(poll_interval=0.05)
`;
  const proc = spawn(python, ["-c", script], { cwd: repo, env: { ...process.env, PYTHONPATH: repo }, stdio: ["ignore", "pipe", "ignore"] });
  let out = "";
  try {
    const origin = await new Promise((ok, fail) => {
      proc.on("exit", (c) => fail(new Error(`serve exited ${c}`)));
      proc.stdout.on("data", (d) => { out += d; const m = out.match(/http:\/\/127\.0\.0\.1:\d+/); if (m) ok(m[0]); });
    });
    await page.goto(origin + at("#/tasks/new"));
    await expect(page.getByRole("radio")).toHaveCount(8);
    await radio(page, "Shadow Hand (right)").check();
    await page.getByLabel("Goal").fill("reach");
    await button(page, "Draft task").click();
    await expect(page.getByRole("alert")).toContainText("not downloaded");
    expect(out).not.toContain("asked");
    await card(page, "Shadow Hand (right)").getByRole("button", { name: /^Download 0\.5 MB/ }).click();
    await expect(card(page, "Shadow Hand (right)")).toContainText("expected 531972");
    expect(out.match(/asked/g)).toHaveLength(1);
  } finally {
    proc.kill();
  }
});
