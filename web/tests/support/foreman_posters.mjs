// Retake the still pictures of the 3D foreman (docs/MASCOT.md, "Assets") after a change to foreman.glb or web/foreman3d.js:
// twice the size they are shown at, transparent, in the pose and light of the canvas. Also cuts the brand mark out of favicon-180.png.
//     cd web && npm ci && node tests/support/foreman_posters.mjs [name ...]
import { spawn } from "node:child_process";
import { writeFileSync } from "node:fs";
import { resolve } from "node:path";
import { chromium } from "@playwright/test";

const web = resolve(import.meta.dirname, "..", "..");
const port = process.env.PW_PORT || "4173";
const server = spawn("node", ["server.mjs"], { cwd: web, env: { ...process.env, PORT: port }, stdio: ["ignore", "pipe", "inherit"] });
await new Promise((ok) => server.stdout.once("data", ok));
const browser = await chromium.launch({ channel: "chrome", args: ["--use-angle=swiftshader", "--enable-unsafe-swiftshader"] });
try {
  const only = process.argv.slice(2);
  const wanted = ([file]) => !only.length || only.includes(file);
  // seconds: far enough into the clip that the pose reads as its state, and not in a blink. size: as shown on the page.
  for (const [file, expr, chest, seconds, size] of [
    ["foreman-default", "neutral", "idle", 4, 200],
    ["chest-running", "focused", "running", 2.8, 200],
    ["chest-pass", "happy", "pass", 4, 200],
    ["chest-fail", "confused", "fail", 7, 200],
    ["pose-three-quarter", "neutral", "idle", 4, 260], // docs hero
    ["pose-front", "neutral", "idle", 4, 120], // README.md
    ["pose-waving", "neutral", "idle", 1.3, 104], // #/new; he waves when he first appears
  ].filter(wanted)) {
    const page = await browser.newPage({ viewport: { width: size, height: size }, deviceScaleFactor: 2 });
    await page.route("**/web/poster.html", (r) => r.fulfill({ contentType: "text/html", body: `<body style="margin:0"><div id="host" style="width:${size}px;height:${size}px"><img src="mascot/foreman-default.png" alt="" width="${size}"></div>` }));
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
  if (wanted(["brand"])) { // the head without its tile: clear what is joined to the corners in the colour of the tile, then shrink
    const page = await browser.newPage({ viewport: { width: 28, height: 28 }, deviceScaleFactor: 2 });
    await page.goto(`http://localhost:${port}/web/fixtures/mascot.html`);
    const url = await page.evaluate(async () => {
      const img = new Image();
      img.src = "/web/mascot/favicon-180.png";
      await img.decode();
      const c = document.createElement("canvas");
      const n = c.width = c.height = img.width;
      const g = c.getContext("2d");
      g.drawImage(img, 0, 0);
      const data = g.getImageData(0, 0, n, n), d = data.data, tile = d.slice(0, 3);
      const todo = [0, n - 1, n * (n - 1), n * n - 1], seen = new Set(todo);
      while (todo.length) {
        const i = todo.pop();
        if (Math.max(...[0, 1, 2].map((k) => Math.abs(d[4 * i + k] - tile[k]))) > 9) continue;
        d[4 * i + 3] = 0;
        for (const j of [i % n ? i - 1 : -1, (i + 1) % n ? i + 1 : -1, i - n, i + n]) if (j >= 0 && j < n * n && !seen.has(j)) { seen.add(j); todo.push(j); }
      }
      g.putImageData(data, 0, 0);
      const small = document.createElement("canvas");
      small.width = small.height = 56;
      const s = small.getContext("2d");
      s.imageSmoothingQuality = "high";
      s.drawImage(c, 0, 0, 56, 56);
      return small.toDataURL();
    });
    writeFileSync(`${web}/mascot/brand.png`, Buffer.from(url.split(",")[1], "base64"));
    await page.close();
  }
} finally {
  await browser.close();
  server.kill();
}
