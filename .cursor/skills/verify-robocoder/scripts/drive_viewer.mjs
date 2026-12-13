// usage: node drive_viewer.mjs <evidence_dir> [data_url_path]
// Drives the real viewer: leaderboard -> run page -> attempt buttons; screenshots after each action and
// writes viewer_state.json with the DOM state observed. Default data is the fixture (deterministic).
import { createRequire } from "node:module";
import { mkdirSync, writeFileSync } from "node:fs";
const require = createRequire((process.env.PWDIR || "/tmp/verify-robocoder-pw") + "/");
const { chromium } = require("playwright-core");
const [evid, data = "/web/fixtures/index.json"] = process.argv.slice(2);
if (!evid) { console.error("usage: drive_viewer.mjs <evidence_dir> [data_path]"); process.exit(2); }
mkdirSync(evid, { recursive: true });
const base = `http://localhost:${process.env.PORT || 4173}`;
const browser = await chromium.launch({ executablePath: "/usr/bin/google-chrome", args: ["--no-sandbox"] });
const page = await browser.newPage({ viewport: { width: 1200, height: 900 } });
const errors = []; page.on("pageerror", (e) => errors.push(String(e))); const missing = []; page.on("response", (r) => r.status() >= 400 && missing.push(`${r.status()} ${r.url()}`));
const state = {};
await page.goto(`${base}/web/index.html?data=${encodeURIComponent(data)}`);
await page.waitForSelector("#leaderboard tbody tr");
state.leaderboardRows = await page.locator("#leaderboard tbody tr").count();
state.matrixText = (await page.locator("#matrix").innerText()).slice(0, 400);
await page.screenshot({ path: `${evid}/01_leaderboard.png` });
const link = page.locator("#matrix a").first();
state.clickedLink = (await link.innerText()).trim();
await link.click();
await page.waitForSelector(".attempts button");
state.url = page.url();
state.attemptButtons = await page.locator(".attempts button").count();
await page.screenshot({ path: `${evid}/02_run.png` });
for (let i = 1; i <= state.attemptButtons; i++) {
  await page.locator(`button[data-attempt="${i}"]`).click();
  state[`attempt${i}`] = {
    pressed: await page.locator(`button[data-attempt="${i}"]`).getAttribute("aria-pressed"),
    failure: (await page.locator("#failure").innerText()).trim(),
    diffLines: await page.locator("#diff span").count(),
    video: await page.locator("video").getAttribute("src").catch(() => null),
  };
  await page.screenshot({ path: `${evid}/03_attempt${i}.png` });
}
state.pageErrors = errors; state.failedRequests = missing; // fixture mp4s 404 (known); real data should have none
writeFileSync(`${evid}/viewer_state.json`, JSON.stringify(state, null, 2));
await browser.close();
console.log(JSON.stringify(state, null, 2));
process.exit(errors.length ? 1 : 0) // only JS exceptions fail the run;
