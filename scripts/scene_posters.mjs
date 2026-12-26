// Retake web/scenes/*.png, the still pictures of the robots in web/scenes3d.js, after rebuilding their models:
//     cd web && npm ci && node ../scripts/scene_posters.mjs
import { spawn } from "node:child_process";
import { createRequire } from "node:module";
import { resolve } from "node:path";

const web = resolve(import.meta.dirname, "..", "web");
const { chromium } = createRequire(`${web}/`)("@playwright/test");
const port = process.env.PW_PORT || "4173";
const server = spawn("node", ["server.mjs"], { cwd: web, env: { ...process.env, PORT: port }, stdio: ["ignore", "pipe", "inherit"] });
await new Promise((ok) => server.stdout.once("data", ok));
const browser = await chromium.launch({ channel: "chrome", args: ["--use-angle=swiftshader", "--enable-unsafe-swiftshader"] });
try {
  for (const name of ["cartpole", "reach", "pick_place", "insert", "biped", "push", "push_wall", "swingup", "acrobot", "gantry"]) {
    const page = await browser.newPage({ viewport: { width: 600, height: 400 } });
    await page.route("**/web/poster.html", (r) => r.fulfill({ contentType: "text/html", body: '<style>body{margin:0}canvas{display:block;width:600px;height:400px}</style><div id="host"></div>' }));
    await page.goto(`http://localhost:${port}/web/poster.html`);
    await page.evaluate(async (scene) => {
      const raf = window.requestAnimationFrame.bind(window);
      window.requestAnimationFrame = () => 1; // the scene stays on its first frame
      const host = document.getElementById("host");
      host.style.cssText = "width:600px;height:400px";
      (await import("/web/scenes3d.js")).show(host, scene);
      while (host.dataset.view !== "3d") await new Promise((ok) => setTimeout(ok, 50));
      await new Promise((ok) => raf(() => raf(ok)));
    }, name);
    await page.screenshot({ path: `${web}/scenes/${name}.png`, omitBackground: true });
    await page.close();
  }
} finally {
  await browser.close();
  server.kill();
}
