// Records docs/videos/playground-shell.mp4: a real screen capture of #/play (Playwright screenshots of system Chrome,
// stitched with ffmpeg; Playwright's own recordVideo needs a downloaded ffmpeg we do not assume)
// replaying real MuJoCo-rendered fixture clips, with caption cards drawn by ffmpeg drawtext.
// Run from web/:  PORT=4202 node server.mjs &  then  PW_PORT=4202 node record-playground.mjs
import { chromium } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

const port = process.env.PW_PORT || "4202";
const out = resolve(import.meta.dirname, "..", "docs", "videos", "playground-shell.mp4");
const dir = mkdtempSync(join(tmpdir(), "pgvid-"));
const data = encodeURIComponent("/web/fixtures/index.json");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const browser = await chromium.launch({ channel: "chrome" });
const ctx = await browser.newContext({ viewport: { width: 1280, height: 720 } });
const page = await ctx.newPage();
const t0 = Date.now();
const frames = [];  // [seconds, file]
let capturing = true;
const startGrab = () => (async () => {
  while (capturing) {
    const t = (Date.now() - t0) / 1000;
    const f = join(dir, `f${String(frames.length).padStart(5, "0")}.jpg`);
    await page.screenshot({ path: f, type: "jpeg", quality: 80 });
    frames.push([t, f]);
  }
})();
const marks = [];  // [startSec, text]
const caption = (text) => marks.push([(Date.now() - t0) / 1000, text]);
const play = async () => { await page.evaluate(() => { const v = document.querySelector("#pane-replay video"); v.muted = true; v.loop = true; return v.play(); }); };

await page.goto(`http://localhost:${port}/web/index.html?data=${data}#/play`);
let grabber = startGrab();
caption("Read-only preview at #/play: three panes, no execution"); await sleep(3500);
caption("Starter templates: each task with its one-line goal"); await page.locator('#templates li[data-task="cartpole_balance"] button').click(); await sleep(3000);
caption("Pick a saved run, then an attempt"); await page.locator("#run-select").selectOption("fixture-claude-cartpole"); await sleep(1500);
caption("Attempt 1 replay: the pole falls (pole_fell)"); await play(); await sleep(5500);
caption("Attempt 2: the controller.py diff vs attempt 1, and it passes");
await page.locator('#play-attempts button[data-attempt="2"]').click(); await play(); await sleep(6000);
caption("Keyboard: arrow keys move between attempts");
await page.locator('#play-attempts button[data-attempt="2"]').focus(); await page.keyboard.press("ArrowLeft"); await play(); await sleep(2500);
await page.keyboard.press("ArrowRight"); await play(); await sleep(2000);
caption("Another task: arm_reach, three failed attempts (timeout)");
await page.locator('#templates li[data-task="arm_reach"] button').click();
await page.locator("#run-select").selectOption("fixture-scripted-arm"); await play(); await sleep(3500);
await page.locator('#play-attempts button[data-attempt="3"]').click(); await play(); await sleep(3500);
const total = (Date.now() - t0) / 1000;
capturing = false; await grabber; await ctx.close(); await browser.close();

const list = join(dir, "frames.txt");
writeFileSync(list, frames.map(([t, f], i) => `file '${f}'\nduration ${((i + 1 < frames.length ? frames[i + 1][0] : total) - t).toFixed(4)}`).join("\n") + `\nfile '${frames.at(-1)[1]}'\n`);
const esc = (s) => s.replace(/[:'\\%]/g, (c) => `\\${c}`);
const font = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf";
const draw = marks.map(([s, text], i) => {
  const e = i + 1 < marks.length ? marks[i + 1][0] : total;
  return `drawtext=fontfile=${font}:text='${esc(text)}':fontcolor=white:fontsize=26:box=1:boxcolor=black@0.75:boxborderw=12:x=(w-text_w)/2:y=h-70:enable='between(t,${s.toFixed(2)},${e.toFixed(2)})'`;
}).join(",");
execFileSync("ffmpeg", ["-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", list, "-vf", `${draw},fps=25,scale=1280:720:out_range=tv,format=yuv420p`,
  "-c:v", "libx264", "-preset", "slow", "-crf", "30", "-movflags", "+faststart", out]);
rmSync(dir, { recursive: true });
console.log(`wrote ${out} (${total.toFixed(1)} s)`);
