import { test, expect } from "@playwright/test";
import { spawn } from "node:child_process";
import { resolve } from "node:path";

const repo = resolve(import.meta.dirname, "..", "..");
const python = process.env.ROBOCODER_PYTHON || "python3";
const scriptedServe = resolve(import.meta.dirname, "support", "scripted_serve.py");

const url = (data, hash) => `/web/index.html?data=${encodeURIComponent(data)}#${hash}`;
const IDX = "/web/fixtures/index.json";
const WB = "/web/fixtures/workbench.json";
const KEY = "sk-ant-test-0123456789abcdefghij";

function watchProblems(page) {
  const problems = [];
  page.on("console", (m) => { if (m.type() === "error") problems.push(m.text()); });
  page.on("pageerror", (e) => problems.push(String(e)));
  return problems;
}

function parseMatrix(str) {
  if (!str || str === "none") return [1, 0, 0, 1, 0, 0];
  const m = str.match(/^matrix\(([^)]+)\)$/);
  if (!m) throw new Error(`unexpected transform: ${str}`);
  return m[1].split(",").map((v) => Number(v.trim()));
}

async function waitTwoFrames(page) {
  await page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
}

async function waitTransitionsSettled(page, selector) {
  await waitTwoFrames(page);
  await expect.poll(async () => page.evaluate((sel) => {
    const el = document.querySelector(sel);
    if (!el) return -1;
    return document.getAnimations()
      .filter((a) => a instanceof CSSTransition && a.effect?.target && el.contains(a.effect.target) && a.playState === "running")
      .length;
  }, selector)).toBe(0);
}

async function startScripted(mode) {
  const proc = spawn(python, [scriptedServe, mode], {
    env: { ...process.env, PYTHONPATH: repo },
    stdio: ["ignore", "pipe", "pipe"],
  });
  const origin = await new Promise((ok, fail) => {
    let out = "";
    const timer = setTimeout(() => fail(new Error("scripted serve did not start: " + out)), 30000);
    proc.on("exit", (c) => fail(new Error("scripted serve exited " + c + ": " + out)));
    for (const s of [proc.stdout, proc.stderr]) {
      s.on("data", (d) => {
        out += d;
        const m = out.match(/http:\/\/127\.0\.0\.1:\d+/);
        if (m) { clearTimeout(timer); ok(m[0]); }
      });
    }
  });
  return { proc, origin };
}

test.describe("desktop 1440x900: solved, failed, tiles, keyboard, reduced motion", () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  test("solved run shows happy/pass foreman in #runcard header with hat-pop, text unchanged, no page scroll", async ({ page }) => {
    const problems = watchProblems(page);
    for (const [data, id] of [[IDX, "fixture-claude-cartpole"], [WB, "wb-claude-cartpole"]]) {
      await page.goto(url(data, `/run/${id}`));
      const fm = page.locator("#runcard #run-foreman");
      await expect(fm).toBeVisible();
      await expect(fm).toHaveAttribute("data-expr", "happy");
      await expect(fm).toHaveAttribute("data-chest", "pass");
      await expect(fm).toHaveAttribute("role", "img");
      await expect(fm).toHaveAttribute("aria-label", /foreman.*passed/i);

      // Existing text and marks stay intact
      await expect(page.locator("#runcard .line")).toContainText("solved the task on attempt 2.");
      await expect(page.locator("#runlist a[aria-current=true] .mark-ok")).toHaveCount(1);

      // 56px inline in header (beside h1, not an extra row) + no page scroll
      const layout = await page.evaluate(() => {
        const svg = document.getElementById("run-foreman");
        const h1 = document.querySelector("#runcard h1");
        const sr = svg.getBoundingClientRect();
        const hr = h1.getBoundingClientRect();
        const hat = getComputedStyle(svg.querySelector(".hat-g"));
        return {
          fmW: sr.width,
          fmLeft: sr.left,
          fmTop: sr.top,
          h1Left: hr.left,
          h1Top: hr.top,
          cardW: document.getElementById("runcard").getBoundingClientRect().width,
          scrollH: document.documentElement.scrollHeight,
          innerH: innerHeight,
          scrollW: document.documentElement.scrollWidth,
          innerW: innerWidth,
          arcOpacity: getComputedStyle(svg.querySelector(".arc")).opacity,
          checkOpacity: getComputedStyle(svg.querySelector(".chest-check")).opacity,
          hatAnim: hat.animationName,
          hatCount: hat.animationIterationCount,
          inlineStyles: document.querySelectorAll("#run-foreman[style], #run-foreman *[style]").length,
        };
      });
      expect(layout.fmW).toBeCloseTo(56, 0);
      expect(layout.fmLeft).toBeLessThan(layout.h1Left);
      expect(Math.abs(layout.fmTop - layout.h1Top)).toBeLessThan(24);
      expect(layout.cardW).toBeCloseTo(440, 0);
      expect(layout.scrollH).toBeLessThanOrEqual(layout.innerH);
      expect(layout.scrollW).toBeLessThanOrEqual(layout.innerW);
      expect(layout.arcOpacity).toBe("1");
      expect(layout.checkOpacity).toBe("1");
      expect(layout.hatAnim).toBe("hat-pop");
      expect(layout.hatCount).toBe("1");
      expect(layout.inlineStyles).toBe(0);
    }
    expect(problems).toEqual([]);
  });

  test("failed, out-of-attempts, and stopped-early runs show confused/fail foreman with hat-slump", async ({ page }) => {
    const problems = watchProblems(page);
    for (const [data, id, lineRe] of [
      [IDX, "fixture-scripted-arm", /ran out of attempts\./],
      [WB, "wb-claude-arm", /ran out of attempts\./],
      [WB, "wb-agy-cartpole", /stopped before the task was solved\./],
    ]) {
      await page.goto(url(data, `/run/${id}`));
      const fm = page.locator("#runcard #run-foreman");
      await expect(fm).toBeVisible();
      await expect(fm).toHaveAttribute("data-expr", "confused");
      await expect(fm).toHaveAttribute("data-chest", "fail");
      await expect(fm).toHaveAttribute("role", "img");
      await expect(fm).toHaveAttribute("aria-label", /foreman.*(failed|stopped)/i);
      await expect(page.locator("#runcard .line")).toContainText(lineRe);
      await expect(page.locator("#runlist a[aria-current=true] .mark-bad")).toHaveCount(1);

      const state = await page.evaluate(() => {
        const svg = document.getElementById("run-foreman");
        const hat = getComputedStyle(svg.querySelector(".hat-g"));
        return {
          xOpacity: getComputedStyle(svg.querySelector(".chest-x")).opacity,
          hatAnim: hat.animationName,
          hatCount: hat.animationIterationCount,
          inlineStyles: document.querySelectorAll("#run-foreman[style], #run-foreman *[style]").length,
          scrollH: document.documentElement.scrollHeight,
          innerH: innerHeight,
        };
      });
      expect(state.xOpacity).toBe("1");
      expect(state.hatAnim).toBe("hat-slump");
      expect(state.hatCount).toBe("1");
      expect(state.inlineStyles).toBe(0);
      expect(state.scrollH).toBeLessThanOrEqual(state.innerH);
    }
    expect(problems).toEqual([]);
  });

  test("clicking attempt tiles or using arrow keys does not change run-level foreman state or rebuild SVG", async ({ page }) => {
    const problems = watchProblems(page);
    // The URL changes before the async re-render, so wait for the rendered tile
    const showing = (n) => expect(page.locator("#strip a[aria-current=step]")).toHaveAttribute("aria-label", new RegExp(`^Attempt ${n},`));
    // Failed run: clicking attempts 1, 2, 3 keeps confused/fail and same SVG element
    await page.goto(url(WB, "/run/wb-claude-arm?a=3"));
    const fm = page.locator("#run-foreman");
    await expect(fm).toHaveAttribute("data-expr", "confused");
    await expect(fm).toHaveAttribute("data-chest", "fail");
    await page.evaluate(() => { window.__fmFail = document.getElementById("run-foreman"); });

    await page.locator("#strip a").nth(0).click();
    await showing(1);
    await expect(fm).toHaveAttribute("data-expr", "confused");
    await expect(fm).toHaveAttribute("data-chest", "fail");
    expect(await page.evaluate(() => document.getElementById("run-foreman") === window.__fmFail)).toBe(true);

    await page.locator("#strip a").nth(1).click();
    await showing(2);
    await expect(fm).toHaveAttribute("data-expr", "confused");
    await expect(fm).toHaveAttribute("data-chest", "fail");
    expect(await page.evaluate(() => document.getElementById("run-foreman") === window.__fmFail)).toBe(true);

    // Solved run: selecting failed attempt 1 via click or ArrowLeft still shows happy/pass (run-level)
    await page.goto(url(WB, "/run/wb-claude-cartpole?a=2"));
    await expect(fm).toHaveAttribute("data-expr", "happy");
    await expect(fm).toHaveAttribute("data-chest", "pass");
    await page.evaluate(() => { 
      window.__fmPass = document.getElementById("run-foreman");
      window.__pop = window.__fmPass.querySelector(".hat-g").getAnimations()[0];
      window.__pop.pause(); // cannot finish on its own: only a rebuild or re-attach can replace it
    });

    await page.keyboard.press("ArrowLeft");
    await showing(1);
    await expect(fm).toHaveAttribute("data-expr", "happy");
    await expect(fm).toHaveAttribute("data-chest", "pass");
    expect(await page.evaluate(() => document.getElementById("run-foreman") === window.__fmPass)).toBe(true);

    await page.keyboard.press("ArrowRight");
    await showing(2);
    await expect(fm).toHaveAttribute("data-expr", "happy");
    await expect(fm).toHaveAttribute("data-chest", "pass");
    expect(await page.evaluate(() => document.getElementById("run-foreman") === window.__fmPass)).toBe(true);
    // hat-pop plays once per opened run: the re-renders above did not restart it
    expect(await page.evaluate(() => window.__pop.animationName === "hat-pop"
      && window.__fmPass.querySelector(".hat-g").getAnimations()[0] === window.__pop)).toBe(true);
    expect(problems).toEqual([]);
  });

  test("keyboard focus on #run-foreman shows focus ring, tips hat, and keeps arrow navigation working", async ({ page }) => {
    const problems = watchProblems(page);
    await page.goto(url(WB, "/run/wb-claude-cartpole?a=2"));
    const fm = page.locator("#run-foreman");
    await expect(fm).toBeVisible();

    // Tab backwards from h1 (which receives route focus) or focus preceding link then Tab to #run-foreman
    await page.locator("#runlist a.all").focus();
    await page.keyboard.press("Tab");
    expect(await page.evaluate(() => document.activeElement?.id)).toBe("run-foreman");
    await waitTransitionsSettled(page, "#run-foreman .hat-tip");

    const focused = await page.evaluate(() => {
      const svg = document.getElementById("run-foreman");
      const s = getComputedStyle(svg);
      const tip = getComputedStyle(svg.querySelector(".hat-tip"));
      return { outlineW: s.outlineWidth, outlineOffset: s.outlineOffset, tipTransform: tip.transform };
    });
    expect(focused.outlineW).toBe("3px");
    expect(focused.outlineOffset).toBe("2px");
    const rad = (-9 * Math.PI) / 180;
    const expectedTip = [Math.cos(rad), Math.sin(rad), -Math.sin(rad), Math.cos(rad), 3 * Math.sin(rad), -3 * Math.cos(rad)];
    const gotTip = parseMatrix(focused.tipTransform);
    for (let i = 0; i < 6; i += 1) expect(gotTip[i]).toBeCloseTo(expectedTip[i], 2);

    // ArrowLeft still navigates attempts while #run-foreman is focused
    await page.keyboard.press("ArrowLeft");
    await expect(page).toHaveURL(/a=1/);

    // Blur returns .hat-tip to identity
    await page.evaluate(() => document.getElementById("run-foreman").blur());
    await waitTransitionsSettled(page, "#run-foreman .hat-tip");
    expect(await page.evaluate(() => getComputedStyle(document.querySelector("#run-foreman .hat-tip")).transform)).toBe("none");
    expect(problems).toEqual([]);
  });

  test("prefers-reduced-motion: no animations on #run-foreman while state attributes and chest shapes render", async ({ page }) => {
    const problems = watchProblems(page);
    await page.emulateMedia({ reducedMotion: "reduce" });

    for (const [id, expr, chest, checkOp, xOp] of [
      ["wb-claude-cartpole", "happy", "pass", "1", "0"],
      ["wb-claude-arm", "confused", "fail", "0", "1"],
    ]) {
      await page.goto(url(WB, `/run/${id}`));
      const fm = page.locator("#run-foreman");
      await expect(fm).toHaveAttribute("data-expr", expr);
      await expect(fm).toHaveAttribute("data-chest", chest);
      await waitTwoFrames(page);

      const info = await page.evaluate(() => {
        const svg = document.getElementById("run-foreman");
        const anims = document.getAnimations().filter((a) => a.effect?.target && svg.contains(a.effect.target));
        return {
          animCount: anims.length,
          svgAnim: getComputedStyle(svg).animationName,
          hatAnim: getComputedStyle(svg.querySelector(".hat-g")).animationName,
          hatTransform: getComputedStyle(svg.querySelector(".hat-g")).transform,
          tipTransition: getComputedStyle(svg.querySelector(".hat-tip")).transitionDuration,
          checkOp: getComputedStyle(svg.querySelector(".chest-check")).opacity,
          xOp: getComputedStyle(svg.querySelector(".chest-x")).opacity,
        };
      });
      expect(info.animCount).toBe(0);
      expect(info.svgAnim).toBe("none");
      expect(info.hatAnim).toBe("none");
      expect(info.hatTransform).toBe("none");
      expect(info.tipTransition).toBe("0s");
      expect(info.checkOp).toBe(checkOp);
      expect(info.xOp).toBe(xOp);
    }

    // Focus tip is also static under reduced motion
    await page.locator("#runlist a.all").focus();
    await page.keyboard.press("Tab");
    expect(await page.evaluate(() => document.activeElement?.id)).toBe("run-foreman");
    await waitTwoFrames(page);
    expect(await page.evaluate(() => getComputedStyle(document.querySelector("#run-foreman .hat-tip")).transform)).toBe("none");
    expect(problems).toEqual([]);
  });
});

test.describe("390px mobile layout", () => {
  test("foreman is 40px inline at start of title line, single-column layout, no sideways scroll, #sim top within +48px", async ({ browser, baseURL }) => {
    const ctx = await browser.newContext({ viewport: { width: 390, height: 844 } });
    const page = await ctx.newPage();
    const problems = watchProblems(page);

    // Pre-mascot baselines measured at 390x844 before Slice 3
    const cases = [
      { data: IDX, id: "fixture-claude-cartpole", expr: "happy", chest: "pass", baseSimTop: 482 },
      { data: IDX, id: "fixture-scripted-arm", expr: "confused", chest: "fail", baseSimTop: 592 },
      { data: WB, id: "wb-claude-cartpole", expr: "happy", chest: "pass", baseSimTop: 583 },
      { data: WB, id: "wb-claude-arm", expr: "confused", chest: "fail", baseSimTop: 572 },
    ];

    for (const c of cases) {
      await page.goto(`${baseURL}${url(c.data, `/run/${c.id}`)}`);
      const fm = page.locator("#runcard #run-foreman");
      await expect(fm).toBeVisible();
      await expect(fm).toHaveAttribute("data-expr", c.expr);
      await expect(fm).toHaveAttribute("data-chest", c.chest);

      const m = await page.evaluate(() => {
        const svg = document.getElementById("run-foreman");
        const h1 = document.querySelector("#runcard h1");
        const card = document.getElementById("runcard");
        const sim = document.getElementById("sim");
        const sr = svg.getBoundingClientRect();
        const hr = h1.getBoundingClientRect();
        const cr = card.getBoundingClientRect();
        const simr = sim.getBoundingClientRect();
        return {
          fmW: sr.width,
          fmLeft: sr.left,
          fmTop: sr.top,
          h1Left: hr.left,
          h1Top: hr.top,
          cardBottom: cr.bottom,
          simTop: simr.top,
          scrollW: document.documentElement.scrollWidth,
          hatAnim: getComputedStyle(svg.querySelector(".hat-g")).animationName,
        };
      });
      expect(m.fmW, c.id).toBeCloseTo(40, 0);
      expect(m.fmLeft, `${c.id} foreman inline before title`).toBeLessThan(m.h1Left);
      expect(Math.abs(m.fmTop - m.h1Top), `${c.id} foreman aligned with title`).toBeLessThan(24);
      expect(m.simTop, `${c.id} single-column (#sim below #runcard)`).toBeGreaterThanOrEqual(m.cardBottom - 1);
      expect(m.simTop - c.baseSimTop, `${c.id} #sim top shift`).toBeLessThanOrEqual(48);
      expect(m.scrollW, `${c.id} no sideways scroll`).toBeLessThanOrEqual(390);
      // 40px mascots do not play per-state hat motion
      expect(m.hatAnim, `${c.id} no hat motion at 40px`).toBe("none");
    }
    expect(problems).toEqual([]);
    await ctx.close();
  });
});

test.describe("live runs and strict CSP through robocoder serve", () => {
  test.describe.configure({ mode: "serial" });
  test.use({ viewport: { width: 1440, height: 900 } });

  const fillNewRun = async (page, attempts) => {
    await page.locator("#nr-task").selectOption("cartpole_balance");
    await page.locator("#nr-provider").selectOption("anthropic");
    await page.locator("#nr-model").selectOption({ label: "Another model" });
    await page.locator("#nr-model-other").fill("claude-test-1");
    await page.locator("#nr-attempts").fill(String(attempts));
    await page.locator("#nr-key").fill(KEY);
  };

  test("live run: focused/running -> determined/running on retry -> happy/pass with hop + hat-pop, same SVG node, strict CSP", async ({ page, request }) => {
    const { proc, origin } = await startScripted("solve");
    try {
      // Strict CSP on served page
      const htmlResp = await request.get(`${origin}/web/index.html`);
      expect(htmlResp.status()).toBe(200);
      const csp = htmlResp.headers()["content-security-policy"] || "";
      expect(csp).toContain("style-src 'self'");
      expect(csp).toContain("script-src 'self'");
      expect(csp).not.toContain("unsafe-inline");

      const problems = watchProblems(page);
      // First load saved runs through robocoder serve to confirm zero CSP/console errors on them too
      await page.goto(`${origin}${url(WB, "/run/wb-claude-arm")}`);
      await expect(page.locator("#run-foreman")).toHaveAttribute("data-expr", "confused");
      await page.goto(`${origin}${url(WB, "/run/wb-claude-cartpole")}`);
      await expect(page.locator("#run-foreman")).toHaveAttribute("data-expr", "happy");
      await expect(page.locator("#run-foreman")).toHaveAttribute("data-chest", "pass");

      // Start live run (attempt 1 fails, attempt 2 passes)
      await page.goto(`${origin}${url(WB, "/new")}`);
      await fillNewRun(page, 3);
      await page.locator("#nr-start").click();
      await expect(page).toHaveURL(/#\/run\/live/);

      // Initial running state: focused + running, hat-tilt + antenna-blink
      const fm = page.locator("#run-foreman");
      await expect(fm).toBeVisible();
      await expect(fm).toHaveAttribute("data-expr", "focused");
      await expect(fm).toHaveAttribute("data-chest", "running");
      await expect(fm).toHaveAttribute("aria-label", /foreman.*running/i);

      const runningInfo = await page.evaluate(() => {
        const svg = document.getElementById("run-foreman");
        window.__liveFm = svg;
        window.__seenTransitions = [];
        const obs = new MutationObserver(() => {
          for (const cls of ["foreman-hop", "foreman-droop", "foreman-retry"]) {
            if (svg.classList.contains(cls)) window.__seenTransitions.push(cls);
          }
        });
        obs.observe(svg, { attributes: true, attributeFilter: ["class"] });
        return {
          hatAnim: getComputedStyle(svg.querySelector(".hat-g")).animationName,
          hatCount: getComputedStyle(svg.querySelector(".hat-g")).animationIterationCount,
          antennaAnim: getComputedStyle(svg.querySelector(".antenna-tip")).animationName,
        };
      });
      expect(runningInfo.hatAnim).toBe("hat-tilt");
      expect(runningInfo.hatCount).toBe("infinite");
      expect(runningInfo.antennaAnim).toBe("antenna-blink");

      // Attempt 1 fails and attempt 2 starts -> determined + running + hat-tug (same SVG node)
      await expect(fm).toHaveAttribute("data-expr", "determined", { timeout: 60000 });
      await expect(fm).toHaveAttribute("data-chest", "running");
      const retryInfo = await page.evaluate(() => {
        const svg = document.getElementById("run-foreman");
        const hat = getComputedStyle(svg.querySelector(".hat-g"));
        return {
          sameNode: svg === window.__liveFm,
          hatAnim: hat.animationName,
          hatCount: hat.animationIterationCount,
        };
      });
      expect(retryInfo.sameNode).toBe(true);
      expect(retryInfo.hatAnim).toBe("hat-tug");
      expect(retryInfo.hatCount).toBe("1");

      // Attempt 2 passes -> flips to happy/pass without reload, plays hop + hat-pop, removes foreman-hop on animationend
      await expect(fm).toHaveAttribute("data-expr", "happy", { timeout: 90000 });
      await expect(fm).toHaveAttribute("data-chest", "pass");
      await expect(fm).toHaveAttribute("aria-label", /foreman.*passed/i);
      await expect(page.locator("#runcard .line")).toContainText("solved the task on attempt 2");

      // Wait for hop (0.6s) animationend cleanup
      await expect.poll(() => page.evaluate(() => document.getElementById("run-foreman").classList.contains("foreman-hop")), { timeout: 5000 }).toBe(false);

      const passInfo = await page.evaluate(() => {
        const svg = document.getElementById("run-foreman");
        const hat = getComputedStyle(svg.querySelector(".hat-g"));
        return {
          sameNode: svg === window.__liveFm,
          seenTransitions: [...window.__seenTransitions],
          hatAnim: hat.animationName,
          hatCount: hat.animationIterationCount,
          inlineStyles: document.querySelectorAll("#run-foreman[style], #run-foreman *[style]").length,
        };
      });
      expect(passInfo.sameNode).toBe(true);
      expect(passInfo.seenTransitions).toContain("foreman-hop");
      expect(passInfo.hatAnim).toBe("hat-pop");
      expect(passInfo.hatCount).toBe("1");
      expect(passInfo.inlineStyles).toBe(0);
      expect(problems).toEqual([]);
    } finally {
      proc.kill();
    }
  });

  test("live run failing out of attempts flips to confused/fail with droop + hat-slump and cleans up on animationend", async ({ page }) => {
    const { proc, origin } = await startScripted("slow");
    try {
      const problems = watchProblems(page);
      await page.goto(`${origin}${url(WB, "/new")}`);
      await fillNewRun(page, 1);
      await page.locator("#nr-start").click();
      await expect(page).toHaveURL(/#\/run\/live/);

      const fm = page.locator("#run-foreman");
      await expect(fm).toHaveAttribute("data-expr", "focused");
      await expect(fm).toHaveAttribute("data-chest", "running");

      await page.evaluate(() => {
        const svg = document.getElementById("run-foreman");
        window.__liveFailFm = svg;
        window.__seenFailTransitions = [];
        new MutationObserver(() => {
          if (svg.classList.contains("foreman-droop")) window.__seenFailTransitions.push("foreman-droop");
        }).observe(svg, { attributes: true, attributeFilter: ["class"] });
      });

      // Single bad attempt finishes -> out of attempts -> confused/fail without reload
      await expect(fm).toHaveAttribute("data-expr", "confused", { timeout: 60000 });
      await expect(fm).toHaveAttribute("data-chest", "fail");
      await expect(page.locator("#runcard .line")).toContainText("ran out of attempts.");

      // Wait for droop (0.45s) animationend cleanup
      await expect.poll(() => page.evaluate(() => document.getElementById("run-foreman").classList.contains("foreman-droop")), { timeout: 5000 }).toBe(false);

      const failInfo = await page.evaluate(() => {
        const svg = document.getElementById("run-foreman");
        const hat = getComputedStyle(svg.querySelector(".hat-g"));
        return {
          sameNode: svg === window.__liveFailFm,
          seenTransitions: [...window.__seenFailTransitions],
          hatAnim: hat.animationName,
          hatCount: hat.animationIterationCount,
          inlineStyles: document.querySelectorAll("#run-foreman[style], #run-foreman *[style]").length,
        };
      });
      expect(failInfo.sameNode).toBe(true);
      expect(failInfo.seenTransitions).toContain("foreman-droop");
      expect(failInfo.hatAnim).toBe("hat-slump");
      expect(failInfo.hatCount).toBe("1");
      expect(failInfo.inlineStyles).toBe(0);
      expect(problems).toEqual([]);
    } finally {
      proc.kill();
    }
  });
});
