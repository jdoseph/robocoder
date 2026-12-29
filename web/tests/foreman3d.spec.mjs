import { test, expect } from "@playwright/test";
import { spawn } from "node:child_process";
import { resolve } from "node:path";

// Software WebGL, so the canvas renders on machines without a GPU (CI).
test.use({ launchOptions: { args: ["--use-angle=swiftshader", "--enable-unsafe-swiftshader"] }, viewport: { width: 1440, height: 900 } });
test.describe.configure({ timeout: 90_000 });

const repo = resolve(import.meta.dirname, "..", "..");
const DOCS = "/docs/index.html";
const home = (hash = "#/", data = "/web/fixtures/workbench.json") => `/web/index.html?data=${encodeURIComponent(data)}${hash}`;
const VIEWS = [{ name: "docs hero", url: DOCS, sel: "#hero-foreman" }, { name: "workbench home", url: home(), sel: "#home-foreman" }];

function watch(page) {
  const seen = { errors: [], three: [], offsite: [] };
  page.on("console", (m) => { if (m.type() === "error" || m.type() === "warning") seen.errors.push(m.text()); });
  page.on("pageerror", (e) => seen.errors.push(String(e)));
  page.on("request", (r) => {
    if (r.url().includes("/vendor/three/")) seen.three.push(r.url());
    if (/^https?:/.test(r.url()) && !/^http:\/\/(localhost|127\.0\.0\.1):/.test(r.url())) seen.offsite.push(r.url());
  });
  return seen;
}
const is3d = (page, sel) => expect(page.locator(sel)).toHaveAttribute("data-view", "3d", { timeout: 45_000 });
// Screenshot pixels, decoded in the page: how many differ from the top-left background pixel, and how many match `test`.
async function pixels(page, sel, test = "false") {
  const b64 = (await page.locator(sel).screenshot()).toString("base64");
  const count = async (src, match) => {
    const img = new Image();
    img.src = `data:image/png;base64,${src}`;
    await img.decode();
    const c = document.createElement("canvas");
    Object.assign(c, { width: img.width, height: img.height });
    const g = c.getContext("2d");
    g.drawImage(img, 0, 0);
    const d = g.getImageData(0, 0, c.width, c.height).data;
    const at = 4 * (10 * c.width + Math.floor(c.width / 2)); // top middle: inside the rounded corners, above the hat
    let drawn = 0, hits = 0;
    for (let i = 0; i < d.length; i += 4) {
      if (Math.abs(d[i] - d[at]) + Math.abs(d[i + 1] - d[at + 1]) + Math.abs(d[i + 2] - d[at + 2]) > 40) drawn++;
      if (match(d[i], d[i + 1], d[i + 2])) hits++;
    }
    return { drawn: drawn / (d.length / 4), hits };
  };
  // sent as source text: the serve CSP blocks new Function() in the page
  return page.evaluate(`(${count})(${JSON.stringify(b64)}, (r, g, b) => ${test})`);
}
async function expectPng(page, sel) {
  await expect(page.locator(sel)).toHaveAttribute("data-view", "png");
  await expect(page.locator(`${sel} img`)).toBeVisible();
  await expect.poll(() => page.locator(`${sel} img`).evaluate((i) => i.naturalWidth)).toBe(sel === "#home-foreman" ? 400 : 1024);
  await expect(page.locator(`${sel} canvas:visible`)).toHaveCount(0);
}

for (const v of VIEWS) {
  test(`${v.name}: draws foreman on a canvas in place of the PNG, with no third-party request`, async ({ page }) => {
    await stepped(page);
    const seen = watch(page);
    await page.goto(v.url);
    await is3d(page, v.sel);
    await expect(page.locator(`${v.sel} canvas`)).toBeVisible();
    await expect(page.locator(`${v.sel} img`)).toBeHidden();
    await frames(page, 0.5);
    expect((await pixels(page, v.sel)).drawn).toBeGreaterThan(0.1);
    // the hat is terracotta: this is foreman, not just any triangle
    expect((await pixels(page, v.sel, "r > 150 && g < 140 && b < 110 && r - b > 70")).hits).toBeGreaterThan(200);
    expect(seen.errors).toEqual([]);
    expect(seen.offsite).toEqual([]);
  });

  test(`${v.name}: a drag turns foreman, and the wheel still scrolls the page`, async ({ page }) => {
    await stepped(page);
    await page.goto(v.url);
    await is3d(page, v.sel);
    const eyes = async () => (await pixels(page, v.sel, "r > 230 && g > 150 && g < 215 && b < 105")).hits;
    await frames(page, 0.7); // eyes wide open: at 0.5 s they are still changing shape
    expect(await eyes()).toBeGreaterThan(10);
    const box = await page.locator(`${v.sel} canvas`).boundingBox();
    const [x, y] = [box.x + box.width / 2, box.y + box.height / 2];
    await page.mouse.move(x, y);
    await page.mouse.down();
    await page.mouse.move(x + box.width / 2, y, { steps: 8 }); // half the height turns the camera half way round
    await frames(page, 1);
    expect(await eyes()).toBe(0); // his back: no eyes, no chest light
    await page.mouse.up();
    if (v.url === DOCS) {
      await page.mouse.wheel(0, 200);
      await expect.poll(() => page.evaluate(() => scrollY)).toBeGreaterThan(0);
    }
  });

  test(`${v.name}: prefers-reduced-motion keeps the PNG and downloads no three.js; turning it off starts 3D, on stops it`, async ({ page }) => {
    const seen = watch(page);
    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.goto(v.url);
    await expectPng(page, v.sel);
    await page.waitForLoadState("networkidle");
    expect(seen.three).toEqual([]);
    await page.emulateMedia({ reducedMotion: "no-preference" });
    await is3d(page, v.sel);
    await page.emulateMedia({ reducedMotion: "reduce" });
    await expectPng(page, v.sel);
    expect(seen.errors).toEqual([]);
  });

  test(`${v.name}: a model that does not load leaves the PNG`, async ({ page }) => {
    const errs = [];
    page.on("pageerror", (e) => errs.push(String(e)));
    await page.route("**/foreman.glb", (r) => r.fulfill({ status: 200, body: "not a model" }));
    const asked = page.waitForRequest("**/foreman.glb");
    await page.goto(v.url);
    await asked;
    await expect(page.locator(`${v.sel} canvas`)).toHaveCount(0);
    await expectPng(page, v.sel);
    expect(errs).toEqual([]);
  });

  test(`${v.name}: a lost WebGL context brings the PNG back`, async ({ page }) => {
    await page.goto(v.url);
    await is3d(page, v.sel);
    await page.locator(`${v.sel} canvas`).evaluate((c) => c.getContext("webgl2").getExtension("WEBGL_lose_context").loseContext());
    await expectPng(page, v.sel);
  });

  test(`${v.name}: Tab passes the canvas and never lands inside it`, async ({ page }) => {
    await page.goto(v.url);
    await is3d(page, v.sel);
    const stops = [];
    for (let i = 0; i < 12; i++) {
      await page.keyboard.press("Tab");
      stops.push(await page.evaluate((sel) => {
        const a = document.activeElement;
        return a.closest(sel) ? "INSIDE" : a === document.body ? "end" : a.id || a.getAttribute("href") || a.tagName;
      }, v.sel));
    }
    expect(stops).not.toContain("INSIDE");
    expect(new Set(stops).size).toBeGreaterThan(1);
    // the stop after the foreman is reachable: the runs list on home, the ledger link in the docs
    expect(stops.some((s) => (v.url === DOCS ? s.includes("runs.csv") : s.startsWith("#/run/")))).toBe(true);
  });
}

test("a WebGL context lost while the model still loads leaves the PNG", async ({ page }) => {
  await page.addInitScript(() => {
    const get = HTMLCanvasElement.prototype.getContext;
    HTMLCanvasElement.prototype.getContext = function (...a) { const c = get.apply(this, a); if (a[0] === "webgl2") window.__gl = c; return c; };
  });
  let release;
  const held = new Promise((ok) => { release = ok; });
  await page.route("**/foreman.glb", async (r) => { await held; await r.continue(); });
  const asked = page.waitForRequest("**/foreman.glb");
  await page.goto(DOCS);
  await asked;
  await page.evaluate(() => new Promise((ok) => { window.__gl.canvas.addEventListener("webglcontextlost", () => ok()); window.__gl.getExtension("WEBGL_lose_context").loseContext(); }));
  const loaded = page.waitForResponse("**/foreman.glb");
  release();
  await loaded;
  await page.waitForTimeout(1500);
  await expectPng(page, "#hero-foreman");
});

test("docs hero loads three.js only once it scrolls into view", async ({ page }) => {
  const seen = watch(page);
  await page.route(`**${DOCS}`, async (r) => {
    const res = await r.fetch();
    await r.fulfill({ response: res, body: (await res.text()).replace('<header class="hero">', '<div style="height:3000px"></div>$&') });
  });
  await page.goto(DOCS);
  await expect(page.locator("#hero-foreman")).toHaveAttribute("data-view", "png");
  await page.waitForLoadState("networkidle");
  expect(seen.three).toEqual([]);
  await page.locator("#hero-foreman").scrollIntoViewIfNeeded();
  await is3d(page, "#hero-foreman");
  expect(seen.three.length).toBe(6);
});

test("docs hero at 390px: canvas above the heading, 200px wide, inside the page", async ({ page }) => {
  await stepped(page);
  const seen = watch(page);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(DOCS);
  await is3d(page, "#hero-foreman");
  await frames(page, 0.5);
  expect((await pixels(page, "#hero-foreman")).drawn).toBeGreaterThan(0.1);
  const box = await page.locator("#hero-foreman canvas").boundingBox();
  expect(box.width).toBe(200);
  expect(box.x).toBeGreaterThanOrEqual(0);
  expect(box.x + box.width).toBeLessThanOrEqual(390);
  expect((await page.locator("h1").boundingBox()).y).toBeGreaterThanOrEqual(box.y + box.height);
  expect(await page.locator("#hero-foreman canvas").evaluate((c) => c.style.touchAction)).toBe("pan-y");
  expect(seen.errors).toEqual([]);
});

for (const hash of ["#/", "#/run/wb-claude-arm"]) test(`${hash} at 390px: the 3D foreman is in the runs drawer, one foreman at a time, no sideways scroll`, async ({ page }) => {
  await stepped(page);
  const seen = watch(page);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(home(hash));
  await expect(page.locator("#run-foreman")).toBeVisible();
  await expect(page.locator("#home-foreman")).toBeHidden();
  await page.waitForLoadState("networkidle");
  expect(seen.three).toEqual([]); // a closed drawer costs nothing
  await page.locator("#drawer-toggle").click();
  await is3d(page, "#home-foreman");
  await frames(page, 0.5);
  expect((await pixels(page, "#home-foreman")).drawn).toBeGreaterThan(0.1);
  expect(await page.locator("#home-foreman canvas").boundingBox()).toMatchObject({ x: 95, width: 200, height: 200 });
  await expect(page.locator("#run-foreman")).toBeHidden();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  expect(seen.errors).toEqual([]);
});

const GREEN = "g > 150 && g - r > 70 && g - b > 50", RED = "r > 180 && g < 110 && b < 115 && Math.abs(g - b) < 12";
test("workbench home: the chest light is green after a pass and red after a fail, and replaces the 2D foreman", async ({ page }) => {
  await stepped(page);
  for (const [solved, chest, colour, other] of [[true, "pass", GREEN, RED], [false, "fail", RED, GREEN]]) {
    await page.route("**/one-run.json", async (r) => {
      const runs = await (await page.request.get("/web/fixtures/workbench.json")).json();
      await r.fulfill({ json: [runs.find((x) => x.solved === solved && !x.stopped_reason)] });
    });
    await page.goto("about:blank");
    await page.goto(home("#/", "/web/fixtures/one-run.json"));
    await is3d(page, "#home-foreman");
    await expect(page.locator("#home-foreman")).toHaveAttribute("data-chest", chest);
    await expect(page.locator("#home-foreman canvas")).toHaveAttribute("aria-label", chest === "pass" ? "foreman, run passed" : "foreman, run failed");
    await frames(page, 1);
    expect((await pixels(page, "#home-foreman", colour)).hits).toBeGreaterThan(8);
    expect((await pixels(page, "#home-foreman", other)).hits).toBeLessThan(5); // the hat has more green than blue, a red chest does not
    await expect(page.locator("#run-foreman")).toBeHidden();
    await page.unroute("**/one-run.json");
  }
});

// A run this tab started, on attempt 1, without a server.
async function liveRun(page) {
  const id = "a".repeat(48);
  await page.addInitScript((run) => {
    if (location.protocol === "about:") return; // no storage there
    sessionStorage.setItem("robocoder.live", JSON.stringify([{ id: run, token: "tok" }]));
    window.EventSource = class {
      constructor() { this.on = {}; this.readyState = 1; window.stream = this; }
      addEventListener(type, f) { this.on[type] = f; }
      close() { this.readyState = 2; }
    };
  }, id);
  await page.route("**/api/session", (r) => r.fulfill({ json: { csrf: "c", tasks: ["acrobot_swingup"], providers: ["anthropic"] } }));
  await page.route(`**/api/runs/${id}`, (r) => r.fulfill({ json: { run_id: id, kind: "run", status: "running", position: null, task: "acrobot_swingup", tasks: ["acrobot_swingup"], trials: 1,
    provider: "http-anthropic", model: "claude-haiku-5-5", max_attempts: 5, error: null, summary: null, events: 1, last_event_id: 1 } }));
}
const attempt1 = (page) => page.evaluate(() => {
  const send = (type, d) => window.stream.on[type]?.({ data: JSON.stringify({ type, ...d }) });
  send("run_started", { task: "acrobot_swingup", agent: "http-anthropic", model: "claude-haiku-5-5", max_attempts: 5 });
  send("attempt_started", { attempt: 1 });
});
const RUN_VIEWS = ["#/", "#/run/live", "#/run/wb-claude-arm", "#/run/wb-claude-cartpole?a=1"];

test("every view with the run list shows the same 3D foreman at the same place and size, and no second one", async ({ page }) => {
  await stepped(page);
  const seen = watch(page);
  await liveRun(page);
  const boxes = [];
  for (const hash of RUN_VIEWS) { // each opened on its own, as from a link or a reload
    await page.goto("about:blank");
    await page.goto(home(hash));
    if (hash === "#/run/live") {
      await expect.poll(() => page.evaluate(() => Boolean(window.stream))).toBe(true); // waitForFunction would wait for a stepped frame
      await attempt1(page);
      await expect(page.locator("#result h2")).toHaveText("Attempt 1 is running");
      await expect(page.locator("#home-foreman")).toHaveAttribute("data-chest", "running");
    }
    await is3d(page, "#home-foreman");
    await expect(page.locator("#runlist > #home-foreman:first-child canvas"), hash).toBeVisible();
    await expect(page.locator("#run-foreman"), hash).toBeHidden();
    boxes.push(await page.locator("#home-foreman canvas").boundingBox());
    expect(await page.evaluate(() => [document.documentElement.scrollHeight - innerHeight, document.documentElement.scrollWidth - innerWidth]), hash).toEqual([0, 0]); // he fits: the page does not scroll
  }
  expect(boxes[0]).toMatchObject({ width: 200, height: 200 });
  for (const [i, box] of boxes.entries()) expect(box, RUN_VIEWS[i]).toEqual(boxes[0]);
  expect(seen.errors).toEqual([]);
});

test("moving between the runs, home and other pages keeps one canvas and loads the model once", async ({ page }) => {
  await stepped(page);
  const seen = watch(page);
  await page.goto(home());
  await is3d(page, "#home-foreman");
  await page.locator("#home-foreman canvas").evaluate((c) => { c.dataset.first = "yes"; });
  const same = page.locator("#home-foreman canvas[data-first=yes]");
  const box = await same.boundingBox();
  await page.locator('#runlist li a[href*="wb-claude-arm"]').click();
  await expect(page.locator("#runcard h1")).toHaveText("arm_reach");
  await expect(page.locator("#home-foreman")).toHaveAttribute("data-chest", "fail"); // the state of the run on screen
  expect(await same.boundingBox()).toEqual(box);
  await page.locator("#nav-leaderboard").click();
  await expect(page.locator("#lb-foreman")).toBeVisible();
  await expect(page.locator("#home-foreman")).toHaveCount(0);
  await page.locator("#nav-runs").click();
  await expect(same).toBeVisible();
  expect(await same.boundingBox()).toEqual(box);
  expect(seen.three.length).toBe(6);
  expect(seen.errors).toEqual([]);
});

for (const hash of ["#/", "#/run/wb-claude-arm"]) {
  test(`${hash}: foreman stands on the page itself, without a box, in 3D and as a picture`, async ({ page }) => {
    await stepped(page);
    await page.addInitScript(() => { // so that the canvas can be read back after a draw
      const get = HTMLCanvasElement.prototype.getContext;
      HTMLCanvasElement.prototype.getContext = function (type, o) { return get.call(this, type, type === "webgl2" ? { ...o, preserveDrawingBuffer: true } : o); };
    });
    await page.goto(home(hash));
    await is3d(page, "#home-foreman");
    await frames(page, 0.5);
    expect(await page.locator("#home-foreman").evaluate((n) => {
      const s = getComputedStyle(n);
      return [s.backgroundColor, s.backgroundImage, s.boxShadow, s.borderTopWidth, s.outlineStyle];
    })).toEqual(["rgba(0, 0, 0, 0)", "none", "none", "0px", "none"]);
    // alpha of the four corners, and of the middle of the body
    const alphas = (sel) => page.locator(sel).evaluate(async (n) => {
      const img = new Image();
      img.src = n.tagName === "CANVAS" ? n.toDataURL() : n.src;
      await img.decode();
      const c = document.createElement("canvas");
      const [w, h] = [c.width, c.height] = [img.width, img.height];
      const g = c.getContext("2d");
      g.drawImage(img, 0, 0);
      return [[0, 0], [w - 1, 0], [0, h - 1], [w - 1, h - 1], [w >> 1, h >> 1]].map(([x, y]) => g.getImageData(x, y, 1, 1).data[3]);
    });
    expect(await alphas("#home-foreman canvas")).toEqual([0, 0, 0, 0, 255]);
    await page.emulateMedia({ reducedMotion: "reduce" });
    await expectPng(page, "#home-foreman");
    expect(await alphas("#home-foreman img")).toEqual([0, 0, 0, 0, 255]);
  });
}

// Drive the real Player over the real model, one 60 fps frame at a time, and record how far the parts move per frame.
async function drive(page, script, dt = 1 / 60) {
  if (page.url() === "about:blank") await page.goto("/web/fixtures/mascot.html");
  return page.evaluate(async ({ script, dt }) => {
    const [THREE, { GLTFLoader }, { Player }] = await Promise.all([import("/web/vendor/three/three.module.min.js"), import("/web/vendor/three/GLTFLoader.min.js"), import("/web/foreman3d.js")]);
    const { scene, animations } = await new GLTFLoader().loadAsync("/web/mascot/foreman.glb");
    const player = new Player(THREE, scene, animations);
    // points well away from the joints, so a turn shows as distance
    const points = [["antenna", [0, 0.1, 0]], ["hat", [0, 0.1, 0.36]], ["head", [0, 0.3, 0.3]], ["claw_outer", [0, -0.18, 0]]].map(([n, at]) => [scene.getObjectByName(n), new THREE.Vector3(...at)]);
    const log = [];
    let before = null, total = 0;
    for (const [clip, seconds] of script) {
      if (clip) player.play(clip);
      for (let i = 0; i < Math.round(seconds / dt); i++) {
        player.update(dt);
        total += dt;
        scene.updateMatrixWorld(true);
        const now = points.map(([bone, at]) => at.clone().applyMatrix4(bone.matrixWorld));
        const sum = player.layers.reduce((s, l) => s + l.weight, 0);
        log.push({ t: total, clip: player.current.name, step: before ? Math.max(...now.map((p, k) => p.distanceTo(before[k]))) : 0, sum, layers: player.layers.length, at: now.map((p) => p.toArray()) });
        before = now;
      }
    }
    return log;
  }, { script, dt });
}
const fastest = (log) => Math.max(...log.map((f) => f.step));

test("player: no state change snaps, even in the middle of another one", async ({ page }) => {
  const clips = ["idle", "thinking", "pass", "fail", "retry", "sleepy", "wave"];
  // The quickest move inside a clip is the claw swinging up, 0.08 units (6% of his height) in a frame.
  for (const c of clips) expect(fastest(await drive(page, [[c, 4.9]])), c).toBeLessThan(0.09);
  const pairs = clips.flatMap((a) => clips.filter((b) => b !== a).flatMap((b) => [[a, 0.9], [b, 0.15]])); // changes at rest and mid-fade
  const again = [["pass", 1], ["fail", 0.1], ["pass", 0.1], ["fail", 0.1], ["pass", 1]]; // the same clips while they still fade out
  const log = await drive(page, [...pairs, ...again]);
  // The longest way in one fade is the arm from "up" to "down". Cutting there would move the claw 0.5 or more in one frame.
  expect(fastest(log)).toBeLessThan(0.12);
  for (const f of log) expect(f.sum).toBeCloseTo(1, 3);
  expect(Math.max(...log.map((f) => f.layers))).toBeLessThanOrEqual(3 * clips.length); // old actions are reused
});

test("player: one-shots hand over to idle before they end, loops do not", async ({ page }) => {
  for (const [clip, seconds] of [["pass", 3.6], ["fail", 4.8], ["retry", 3], ["wave", 3]]) {
    const log = await drive(page, [[clip, seconds + 0.6]]);
    const change = log.find((f) => f.clip === "idle");
    expect(change.t, clip).toBeGreaterThan(seconds - 0.5);
    expect(change.t, clip).toBeLessThan(seconds - 0.3);
    expect(fastest(log.filter((f) => f.t > seconds - 0.4)), clip).toBeLessThan(0.09);
  }
  for (const clip of ["idle", "thinking", "sleepy"]) expect((await drive(page, [[clip, 14]])).at(-1).clip).toBe(clip);
});

test("player: the pose depends on the time passed, not on the frame rate", async ({ page }) => {
  const script = [["idle", 1], ["pass", 2], ["thinking", 1.5]];
  const [fast, slow] = [(await drive(page, script, 1 / 120)).at(-1), (await drive(page, script, 1 / 30)).at(-1)];
  expect(slow.t).toBeCloseTo(fast.t, 5);
  fast.at.forEach((p, k) => p.forEach((v, axis) => expect(Math.abs(v - slow.at[k][axis])).toBeLessThan(0.02)));
});

// Replaces the frame clock before the page starts: frames run only when the test calls __frame(ms).
// Every test that looks at pixels needs it: without a GPU, drawing nonstop starves the screenshots (#118).
async function stepped(page) {
  await page.addInitScript(() => {
    const real = window.requestAnimationFrame.bind(window);
    (function beat() { real(beat); })(); // the browser itself keeps drawing, so observers still fire
    let queue = [], now = 0, id = 0;
    window.requestAnimationFrame = (f) => { queue.push([++id, f]); return id; };
    window.cancelAnimationFrame = (i) => { queue = queue.filter(([k]) => k !== i); };
    performance.now = () => now;
    window.__queued = () => queue.length;
    window.__frame = (ms) => { now += ms; const due = queue; queue = []; for (const [, f] of due) f(now); };
  });
}
const frames = (page, seconds) => page.evaluate((n) => { for (let i = 0; i < n; i++) window.__frame(1000 / 30); }, Math.round(seconds * 30));

test("docs hero: foreman waves once, then idles; a new state plays its clip and returns to idle", async ({ page }) => {
  await stepped(page);
  await page.goto("/web/fixtures/mascot.html");
  await page.setContent('<div id="h" style="width:200px;height:200px"><img src="/web/mascot/pose-front.png" alt="foreman"></div>');
  await page.evaluate(async () => { window.foreman = (await import("/web/foreman3d.js")).mount(document.getElementById("h")); });
  await is3d(page, "#h");
  const motion = (m) => expect(page.locator("#h")).toHaveAttribute("data-motion", m);
  await frames(page, 0.5);
  await motion("wave");
  await frames(page, 2.5);
  await motion("idle");
  await page.evaluate(() => window.foreman.setState({ expr: "happy", chest: "pass" }));
  await frames(page, 1);
  await motion("pass");
  await page.evaluate(() => window.foreman.setState({ expr: "happy", chest: "pass" })); // the same state again: no restart
  await frames(page, 2.6);
  await motion("idle");
  await page.evaluate(() => window.foreman.setState({ expr: "focused", chest: "running" }));
  await frames(page, 6);
  await motion("thinking");
});

test("the frame loop stops while the tab is hidden or foreman is off screen, and a long gap does not skip ahead", async ({ page }) => {
  await stepped(page);
  await page.goto("/web/fixtures/mascot.html");
  await page.setContent('<div id="h" style="width:200px;height:200px"><img src="/web/mascot/pose-front.png" alt="foreman"></div><div style="height:4000px"></div>');
  await page.evaluate(async () => { window.foreman = (await import("/web/foreman3d.js")).mount(document.getElementById("h")); });
  await is3d(page, "#h");
  const queued = () => page.evaluate(() => window.__queued());
  const hide = (hidden) => page.evaluate((h) => { Object.defineProperty(document, "hidden", { value: h, configurable: true }); document.dispatchEvent(new Event("visibilitychange")); }, hidden);
  expect(await queued()).toBe(1);
  await hide(true);
  expect(await queued()).toBe(0);
  await hide(false);
  expect(await queued()).toBe(1);
  await page.evaluate(() => scrollTo(0, 3000));
  await expect.poll(queued).toBe(0);
  await page.evaluate(() => scrollTo(0, 0));
  await expect.poll(queued).toBe(1);
  await frames(page, 0.1);
  await page.evaluate(() => window.__frame(60_000)); // a minute in one frame counts as a tenth of a second
  await frames(page, 0.1); // the hand-over to idle would come one frame later
  await expect(page.locator("#h")).toHaveAttribute("data-motion", "wave");
});

test("after a drag foreman eases back to face the reader", async ({ page }) => {
  await stepped(page);
  await page.goto("/web/fixtures/mascot.html");
  await page.setContent('<body style="margin:0;background:#eeecea"><div id="h" style="width:200px;height:200px"><img src="/web/mascot/pose-front.png" alt="foreman"></div>');
  await page.evaluate(async () => { window.foreman = (await import("/web/foreman3d.js")).mount(document.getElementById("h")); });
  await is3d(page, "#h");
  await frames(page, 4);
  const eyes = async () => (await pixels(page, "#h", "r > 230 && g > 150 && g < 215 && b < 105")).hits;
  const before = await eyes();
  expect(before).toBeGreaterThan(10);
  await page.mouse.move(60, 100);
  await page.mouse.down();
  await page.mouse.move(150, 100, { steps: 6 });
  await frames(page, 1);
  expect(await eyes()).toBe(0); // held: he stays turned away
  await page.mouse.up();
  await frames(page, 0.1);
  expect(await eyes()).toBe(0); // released: no jump
  await frames(page, 5);
  expect(await eyes()).toBeGreaterThan(before / 2);
});

// Each light map pixel takes hundreds of samples. At three.js's default size that froze a page without a GPU for 4 to 7 s on 2 cores.
test("the light map stays small, so loading does not freeze a page without a GPU", async ({ page }) => {
  await page.addInitScript(() => {
    window.__light = [];
    const gl = WebGL2RenderingContext.prototype, { texImage2D, texStorage2D } = gl;
    gl.texImage2D = function (...a) { if (a[2] === gl.RGBA16F && a.length >= 9) window.__light.push(a[3] * a[4]); return texImage2D.apply(this, a); };
    gl.texStorage2D = function (...a) { if (a[2] === gl.RGBA16F) window.__light.push(a[3] * a[4]); return texStorage2D.apply(this, a); };
  });
  await page.goto(DOCS);
  await is3d(page, "#hero-foreman");
  const sizes = await page.evaluate(() => window.__light);
  expect(sizes.length).toBeGreaterThan(0);
  expect(Math.max(...sizes)).toBeLessThanOrEqual(336 * 256); // default: 768 * 1024
});

test("under robocoder serve (strict CSP) the home foreman renders with zero console errors", async ({ page }) => {
  const proc = spawn(process.env.ROBOCODER_PYTHON || "python3", ["-m", "robocoder.cli", "serve", "--port", "0"], { cwd: repo, env: { ...process.env, PYTHONPATH: repo }, stdio: ["ignore", "pipe", "pipe"] });
  try {
    const origin = await new Promise((ok, fail) => {
      let out = "";
      const timer = setTimeout(() => fail(new Error(`serve did not start: ${out}`)), 30_000);
      proc.on("exit", (c) => fail(new Error(`serve exited ${c}: ${out}`)));
      for (const s of [proc.stdout, proc.stderr]) s.on("data", (d) => { out += d; const m = out.match(/http:\/\/127\.0\.0\.1:\d+/); if (m) { clearTimeout(timer); ok(m[0]); } });
    });
    await stepped(page);
    const seen = watch(page);
    await page.goto(origin + home());
    await is3d(page, "#home-foreman");
    await frames(page, 0.5);
    expect((await pixels(page, "#home-foreman")).drawn).toBeGreaterThan(0.1);
    expect(seen.errors).toEqual([]);
    expect(seen.offsite).toEqual([]);
  } finally { proc.kill(); }
});
