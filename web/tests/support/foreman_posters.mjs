// Retake the still pictures of the 3D foreman above the runs list (web/mascot/foreman-default.png and chest-*.png) after a
// change to foreman.glb or web/foreman3d.js: 400 px for a 200 px box, transparent, in the pose and light of the canvas.
//     cd web && npm ci && node tests/support/foreman_posters.mjs
import { spawn } from "node:child_process";
import { resolve } from "node:path";
import { chromium } from "@playwright/test";

const web = resolve(import.meta.dirname, "..", "..");
const port = process.env.PW_PORT || "4173";
const server = spawn("node", ["server.mjs"], { cwd: web, env: { ...process.env, PORT: port }, stdio: ["ignore", "pipe", "inherit"] });
await new Promise((ok) => server.stdout.once("data", ok));
const browser = await chromium.launch({ channel: "chrome", args: ["--use-angle=swiftshader", "--enable-unsafe-swiftshader"] });
try {
  // seconds: far enough into the clip that the pose reads as its state
  for (const [file, expr, chest, seconds] of [["foreman-default", "neutral", "idle", 4], ["chest-running", "focused", "running", 2.8], ["chest-pass", "happy", "pass", 4], ["chest-fail", "confused", "fail", 6]]) {
    const page = await browser.newPage({ viewport: { width: 200, height: 200 }, deviceScaleFactor: 2 });
    await page.route("**/web/poster.html", (r) => r.fulfill({ contentType: "text/html", body: '<body style="margin:0"><div id="host" style="width:200px;height:200px"><img src="mascot/pose-front.png" alt="" width="200"></div>' }));
    await page.goto(`http://localhost:${port}/web/poster.html`);
    await page.evaluate(async ([state, n]) => {
      const raf = window.requestAnimationFrame.bind(window);
      let next = null, now = 0;
      performance.now = () => now;
      window.requestAnimationFrame = (f) => { next = f; return 1; };
      const host = document.getElementById("host");
      (await import("/web/foreman3d.js")).mount(host, state);
      while (host.dataset.view !== "3d") await new Promise((ok) => setTimeout(ok, 50));
      for (let i = 0; i < n * 30; i++) next(now += 1000 / 30);
      await new Promise((ok) => raf(() => raf(ok)));
    }, [{ expr, chest }, seconds]);
    await page.screenshot({ path: `${web}/mascot/${file}.png`, omitBackground: true });
    await page.close();
  }
} finally {
  await browser.close();
  server.kill();
}
