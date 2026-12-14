// Screenshots for docs/videos/serve.mp4 (scripts/make_videos.py serve): the viewer loaded through `robocoder serve`
// and a page on another origin failing to call its API. Usage: node record-serve.mjs http://127.0.0.1:PORT OUTDIR
import { chromium } from "@playwright/test";
import { join } from "node:path";

const [origin, outdir] = process.argv.slice(2);
const browser = await chromium.launch({ channel: "chrome" });
const page = await (await browser.newContext({ viewport: { width: 960, height: 540 } })).newPage();
const data = encodeURIComponent("/web/fixtures/index.json");
await page.goto(`${origin}/web/index.html?data=${data}`);
await page.locator("#leaderboard tbody tr").first().waitFor();
await page.screenshot({ path: join(outdir, "viewer_leaderboard.png") });
await page.locator("#matrix a", { hasText: "✓ 2 att" }).click();
await page.locator('button[data-attempt="2"]').click();
await page.locator("#diff .add").first().waitFor();
await page.screenshot({ path: join(outdir, "viewer_run.png") });

// a hostile page on http://evil.example tries to start a run and to read the session token
await page.route("http://evil.example/**", (r) => r.fulfill({ contentType: "text/html", body: "<body style='font:22px monospace;background:#1a0f12;color:#ffd7d7;padding:24px'><h2>http://evil.example (another origin)</h2><pre id=o>running...</pre>" }));
await page.goto("http://evil.example/");
const lines = await page.evaluate(async (target) => {
  const out = [];
  try {
    await fetch(`${target}/api/runs`, { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
    out.push("POST /api/runs  -> reached server");
  } catch (e) { out.push("POST /api/runs  -> BLOCKED by browser"); }
  try {
    await (await fetch(`${target}/api/session`)).json();
    out.push("GET /api/session -> token read");
  } catch (e) { out.push("GET /api/session -> BLOCKED (token unreadable)"); }
  document.getElementById("o").textContent = out.join("\n");
  return out;
}, origin);
console.log(lines.join("\n"));
await page.screenshot({ path: join(outdir, "evil.png") });
await browser.close();
