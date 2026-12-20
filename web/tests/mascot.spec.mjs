import { test, expect } from "@playwright/test";
import { readFileSync } from "node:fs";
import { spawn } from "node:child_process";
import { resolve } from "node:path";

const repo = resolve(import.meta.dirname, "..", "..");
const mascotCssPath = resolve(import.meta.dirname, "..", "mascot.css");
const python = process.env.ROBOCODER_PYTHON || "python3";
const SPRING_COMPUTED = "cubic-bezier(0.34, 1.56, 0.64, 1)";

function parseMatrix(str) {
  if (!str || str === "none") return [1, 0, 0, 1, 0, 0];
  const m = str.match(/^matrix\(([^)]+)\)$/);
  if (!m) throw new Error(`unexpected transform: ${str}`);
  return m[1].split(",").map((v) => Number(v.trim()));
}

function parseKeyframes(css) {
  const clean = css.replace(/\/\*[\s\S]*?\*\//g, "");
  const out = new Map();
  const re = /@(?:-webkit-)?keyframes\s+(?:"([^"]+)"|'([^']+)'|([a-zA-Z0-9_-]+))\s*\{/g;
  let match;
  while ((match = re.exec(clean)) !== null) {
    const name = match[1] || match[2] || match[3];
    let i = match.index + match[0].length;
    let depth = 1;
    const start = i;
    while (i < clean.length && depth > 0) {
      if (clean[i] === "{") depth += 1;
      else if (clean[i] === "}") depth -= 1;
      i += 1;
    }
    if (depth !== 0) throw new Error(`unclosed @keyframes ${name}`);
    const body = clean.slice(start, i - 1);
    const props = out.get(name) || [];
    const blockRe = /\{([^}]*)\}/g;
    let bm;
    while ((bm = blockRe.exec(body)) !== null) {
      for (const decl of bm[1].split(";")) {
        const trimmed = decl.trim();
        if (!trimmed) continue;
        const colon = trimmed.indexOf(":");
        if (colon === -1) continue;
        props.push(trimmed.slice(0, colon).trim().toLowerCase());
      }
    }
    out.set(name, props);
  }
  return out;
}

function watchProblems(page) {
  const problems = [];
  page.on("console", (m) => { if (m.type() === "error" || m.type() === "warning") problems.push(m.text()); });
  page.on("pageerror", (e) => problems.push(String(e)));
  return problems;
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

test("mascot.css @keyframes use only transform and opacity and include all spec keyframes", () => {
  const css = readFileSync(mascotCssPath, "utf8");
  const kfs = parseKeyframes(css);
  const required = [
    "bob", "roll", "blink", "scan", "ring", "hop", "droop", "retry",
    "hat-settle", "hat-tilt", "antenna-blink", "hat-nod", "hat-pop",
    "hat-slump", "hat-tug", "hat-slide", "arm-nudge",
  ];
  for (const name of required) {
    expect(kfs.has(name), `missing @keyframes ${name}`).toBe(true);
    expect(kfs.get(name).length, `empty @keyframes ${name}`).toBeGreaterThan(0);
  }
  expect(kfs.has("hat-tip")).toBe(false);
  for (const [name, props] of kfs.entries()) {
    for (const p of props) {
      expect(["transform", "opacity"], `keyframe ${name} animates disallowed property ${p}`).toContain(p);
    }
  }
});

test("foreman component renders expressions, chest states, blink/scan, setState, and no inline styles", async ({ page }) => {
  const problems = watchProblems(page);

  await page.goto("/web/fixtures/mascot.html");
  await expect(page.locator("#live-foreman")).toBeVisible();

  const meta = await page.evaluate(() => {
    const svg = document.getElementById("live-foreman");
    const children = [...svg.children].map((c) => c.getAttribute("class") || c.tagName);
    const hatG = svg.querySelector(".hat-g");
    const hatTip = svg.querySelector(".hat-tip");
    return {
      tag: svg.tagName.toLowerCase(),
      hasForemanClass: svg.classList.contains("foreman"),
      role: svg.getAttribute("role"),
      label: svg.getAttribute("aria-label"),
      eyeCount: svg.querySelectorAll(".eye").length,
      gazeIdx: children.indexOf("gaze"),
      hatTipIdx: children.indexOf("hat-tip"),
      hatInsideTip: Boolean(svg.querySelector(".hat-tip > .hat-g")),
      hatBox: getComputedStyle(hatG).transformBox,
      tipBox: getComputedStyle(hatTip).transformBox,
      // Confirm helper classes work outside .foreman too (no broken var(--fm-spring)).
      hopHelperAnim: (() => {
        const div = document.createElement("div");
        div.className = "foreman-hop";
        document.body.append(div);
        const anim = getComputedStyle(div).animationName;
        div.remove();
        return anim;
      })(),
    };
  });
  expect(meta.tag).toBe("svg");
  expect(meta.hasForemanClass).toBe(true);
  expect(meta.role).toBe("img");
  expect(meta.label).toBeTruthy();
  expect(meta.eyeCount).toBe(2);
  expect(meta.hatTipIdx).toBeGreaterThan(meta.gazeIdx);
  expect(meta.hatInsideTip).toBe(true);
  expect(meta.hatBox).toBe("fill-box");
  expect(meta.tipBox).toBe("fill-box");
  expect(meta.hopHelperAnim).toBe("hop");

  // Neutral has blink animation and idle chest has hidden check/x/ring.
  const neutral = await page.evaluate(() => {
    const el = document.getElementById("live-foreman");
    const [e1, e2] = el.querySelectorAll(".eye");
    const ring = el.querySelector(".chest-ring");
    return {
      anims: document.getAnimations()
        .filter((a) => a.effect?.target && el.contains(a.effect.target))
        .map((a) => a.animationName),
      t1: getComputedStyle(e1).transform,
      t2: getComputedStyle(e2).transform,
      arc: getComputedStyle(el.querySelector(".arc")).opacity,
      under: getComputedStyle(el.querySelector(".under")).opacity,
      check: getComputedStyle(el.querySelector(".chest-check")).opacity,
      x: getComputedStyle(el.querySelector(".chest-x")).opacity,
      ringOpacity: getComputedStyle(ring).opacity,
      ringAnim: getComputedStyle(ring).animationName,
    };
  });
  expect(neutral.anims).toContain("blink");
  expect(neutral.arc).toBe("0");
  expect(neutral.under).toBe("0");
  expect(neutral.check).toBe("0");
  expect(neutral.x).toBe("0");
  expect(neutral.ringOpacity).toBe("0");
  expect(neutral.ringAnim).toBe("none");

  const setAndWait = async (opts) => {
    await page.evaluate((o) => window.__mascot.setState(document.getElementById("live-foreman"), o), opts);
    await waitTransitionsSettled(page, "#live-foreman");
  };

  const seenT1 = new Set([neutral.t1]);
  for (const expr of ["focused", "determined", "sleepy", "confused"]) {
    await setAndWait({ expr, chest: "idle" });
    const state = await page.evaluate(() => {
      const el = document.getElementById("live-foreman");
      const [e1, e2] = el.querySelectorAll(".eye");
      return {
        attr: el.getAttribute("data-expr"),
        eyeCount: el.querySelectorAll(".eye").length,
        t1: getComputedStyle(e1).transform,
        t2: getComputedStyle(e2).transform,
        eyeOpacity: getComputedStyle(e1).opacity,
        arc: getComputedStyle(el.querySelector(".arc")).opacity,
        under: getComputedStyle(el.querySelector(".under")).opacity,
        anims: document.getAnimations()
          .filter((a) => a.effect?.target && el.contains(a.effect.target))
          .map((a) => a.animationName),
      };
    });
    expect(state.attr).toBe(expr);
    expect(state.eyeCount).toBe(2);
    expect(state.t1, `${expr} left eye transform should differ from neutral`).not.toBe(neutral.t1);
    expect(state.t2, `${expr} right eye transform should differ from neutral`).not.toBe(neutral.t2);
    seenT1.add(state.t1);
    if (expr === "confused") {
      expect(state.t1).not.toBe(state.t2);
    }
    if (expr === "sleepy") {
      expect(Number(state.eyeOpacity)).toBeCloseTo(0.75, 2);
    }
    expect(state.under).toBe(expr === "determined" ? "1" : "0");
    if (expr === "focused") expect(state.anims).toContain("scan");
    expect(state.arc).toBe("0");
  }
  // All 4 transformed expressions + neutral have pairwise distinct left-eye transforms.
  expect(seenT1.size).toBe(5);

  // Happy shows .arc at opacity 1 and pass chest shows .chest-check with no ring animation.
  await setAndWait({ expr: "happy", chest: "pass" });
  const happy = await page.evaluate(() => {
    const el = document.getElementById("live-foreman");
    return {
      expr: el.getAttribute("data-expr"),
      chest: el.getAttribute("data-chest"),
      arc: getComputedStyle(el.querySelector(".arc")).opacity,
      eye: getComputedStyle(el.querySelector(".eye")).opacity,
      check: getComputedStyle(el.querySelector(".chest-check")).opacity,
      x: getComputedStyle(el.querySelector(".chest-x")).opacity,
      ringAnim: getComputedStyle(el.querySelector(".chest-ring")).animationName,
    };
  });
  expect(happy.expr).toBe("happy");
  expect(happy.chest).toBe("pass");
  expect(happy.arc).toBe("1");
  expect(happy.eye).toBe("0");
  expect(happy.check).toBe("1");
  expect(happy.x).toBe("0");
  expect(happy.ringAnim).toBe("none");

  // Chest fail shows .chest-x with no ring animation.
  await setAndWait({ expr: "confused", chest: "fail" });
  const failChest = await page.evaluate(() => {
    const el = document.getElementById("live-foreman");
    return {
      check: getComputedStyle(el.querySelector(".chest-check")).opacity,
      x: getComputedStyle(el.querySelector(".chest-x")).opacity,
      ringAnim: getComputedStyle(el.querySelector(".chest-ring")).animationName,
    };
  });
  expect(failChest.check).toBe("0");
  expect(failChest.x).toBe("1");
  expect(failChest.ringAnim).toBe("none");

  // Chest running animates .chest-ring.
  await setAndWait({ expr: "focused", chest: "running" });
  const runningChest = await page.evaluate(() => {
    const el = document.getElementById("live-foreman");
    const ring = el.querySelector(".chest-ring");
    return {
      ringAnim: getComputedStyle(ring).animationName,
      ringDuration: getComputedStyle(ring).animationDuration,
      check: getComputedStyle(el.querySelector(".chest-check")).opacity,
      x: getComputedStyle(el.querySelector(".chest-x")).opacity,
    };
  });
  expect(runningChest.ringAnim).toBe("ring");
  expect(runningChest.ringDuration).toBe("1.4s");
  expect(runningChest.check).toBe("0");
  expect(runningChest.x).toBe("0");

  // Zero inline style attributes anywhere on .foreman or its descendants.
  expect(await page.locator(".foreman[style], .foreman *[style]").count()).toBe(0);
  expect(problems).toEqual([]);
});

test("per-state hat motion: names, durations, easings, iteration counts, overrides, sampling, and small mascots", async ({ page }) => {
  const problems = watchProblems(page);
  await page.goto("/web/fixtures/mascot.html");
  await expect(page.locator("#live-foreman")).toBeVisible();

  const expected = [
    { expr: "neutral", motion: null, name: "hat-settle", duration: "6.4s", easing: "ease-in-out", count: "infinite" },
    { expr: "focused", motion: null, name: "hat-tilt", duration: "2.4s", easing: "ease-in-out", count: "infinite", antenna: "antenna-blink" },
    { expr: "neutral", motion: "running", name: "hat-nod", duration: "3.2s", easing: "ease-in-out", count: "infinite" },
    { expr: "happy", motion: null, name: "hat-pop", duration: "3.6s", easing: SPRING_COMPUTED, count: "1" },
    { expr: "confused", motion: null, name: "hat-slump", duration: "4.8s", easing: "ease-in-out", count: "1" },
    { expr: "determined", motion: null, name: "hat-tug", duration: "3s", easing: SPRING_COMPUTED, count: "1" },
    { expr: "sleepy", motion: null, name: "hat-slide", duration: "8s", easing: "ease-in-out", count: "infinite" },
  ];

  const exprNames = new Set();
  const allNames = new Set();

  for (const row of expected) {
    await page.evaluate((r) => {
      window.__mascot.setState(document.getElementById("live-foreman"), { expr: r.expr, chest: "idle", motion: r.motion });
    }, row);
    await waitTwoFrames(page);

    const got = await page.evaluate(() => {
      const el = document.getElementById("live-foreman");
      const hs = getComputedStyle(el.querySelector(".hat-g"));
      const ts = getComputedStyle(el.querySelector(".antenna-tip"));
      return {
        name: hs.animationName,
        duration: hs.animationDuration,
        easing: hs.animationTimingFunction,
        count: hs.animationIterationCount,
        antennaName: ts.animationName,
        antennaDuration: ts.animationDuration,
        antennaEasing: ts.animationTimingFunction,
        antennaCount: ts.animationIterationCount,
      };
    });
    expect(got.name, `state ${row.motion || row.expr}`).toBe(row.name);
    expect(got.duration, `duration ${row.motion || row.expr}`).toBe(row.duration);
    expect(got.easing, `easing ${row.motion || row.expr}`).toBe(row.easing);
    expect(got.count, `iterationCount ${row.motion || row.expr}`).toBe(row.count);
    if (row.antenna) {
      expect(got.antennaName).toBe(row.antenna);
      expect(got.antennaDuration).toBe("2.4s");
      expect(got.antennaEasing).toBe("ease-in-out");
      expect(got.antennaCount).toBe("infinite");
    } else {
      expect(got.antennaName).toBe("none");
    }
    allNames.add(got.name);
    if (!row.motion) exprNames.add(got.name);
  }
  expect(exprNames.size).toBe(6);
  expect(allNames.size).toBe(7);

  // Explicit data-motion overrides data-expr for every motion value (including suppressing antenna-blink).
  const overrides = [
    { expr: "happy", motion: "idle", name: "hat-settle", antenna: "none" },
    { expr: "neutral", motion: "thinking", name: "hat-tilt", antenna: "antenna-blink" },
    { expr: "focused", motion: "running", name: "hat-nod", antenna: "none" },
    { expr: "neutral", motion: "pass", name: "hat-pop", antenna: "none" },
    { expr: "neutral", motion: "fail", name: "hat-slump", antenna: "none" },
    { expr: "neutral", motion: "retry", name: "hat-tug", antenna: "none" },
    { expr: "neutral", motion: "sleepy", name: "hat-slide", antenna: "none" },
  ];
  for (const ov of overrides) {
    await page.evaluate((o) => window.__mascot.setState(document.getElementById("live-foreman"), o), ov);
    await waitTwoFrames(page);
    const got = await page.evaluate(() => {
      const el = document.getElementById("live-foreman");
      return {
        hat: getComputedStyle(el.querySelector(".hat-g")).animationName,
        antenna: getComputedStyle(el.querySelector(".antenna-tip")).animationName,
      };
    });
    expect(got.hat, `override ${ov.expr} -> ${ov.motion}`).toBe(ov.name);
    expect(got.antenna, `antenna override ${ov.expr} -> ${ov.motion}`).toBe(ov.antenna);
  }

  // Deterministic sampling: looping idle state differs between two times.
  await page.evaluate(() => window.__mascot.setState(document.getElementById("live-foreman"), { expr: "neutral" }));
  await waitTwoFrames(page);
  const idleTransforms = await page.evaluate(() => {
    const hat = document.querySelector("#live-foreman .hat-g");
    const anim = document.getAnimations().find((a) => a.effect?.target === hat && a.animationName === "hat-settle");
    anim.pause();
    anim.currentTime = 0;
    const t0 = getComputedStyle(hat).transform;
    anim.currentTime = 3200;
    const tHalf = getComputedStyle(hat).transform;
    return { t0, tHalf };
  });
  expect(idleTransforms.t0).not.toBe(idleTransforms.tHalf);

  // Deterministic sampling: pass pop reaches negative translateY of at least 30 at 68% keyframe (2448ms).
  await page.evaluate(() => window.__mascot.setState(document.getElementById("live-foreman"), { expr: "happy", chest: "pass" }));
  await waitTwoFrames(page);
  const popMatrix = await page.evaluate(() => {
    const hat = document.querySelector("#live-foreman .hat-g");
    const anim = document.getAnimations().find((a) => a.effect?.target === hat && a.animationName === "hat-pop");
    anim.pause();
    anim.currentTime = 0.68 * 3600;
    return getComputedStyle(hat).transform;
  });
  expect(parseMatrix(popMatrix)[5]).toBeLessThanOrEqual(-30);

  // Small (28px, 40px) mascots do not run loops or per-state hat motion, and keep hover/focus tip transition.
  const smalls = await page.evaluate(() => {
    return ["sm28-foreman", "sm40-foreman"].map((id) => {
      const el = document.getElementById(id);
      const anims = document.getAnimations().filter((a) => a.effect?.target && el.contains(a.effect.target));
      const tipStyle = getComputedStyle(el.querySelector(".hat-tip"));
      return {
        id,
        animCount: anims.length,
        hatAnim: getComputedStyle(el.querySelector(".hat-g")).animationName,
        antennaAnim: getComputedStyle(el.querySelector(".antenna-tip")).animationName,
        tipTransition: tipStyle.transitionDuration,
        tipEasing: tipStyle.transitionTimingFunction,
      };
    });
  });
  for (const s of smalls) {
    expect(s.animCount, `${s.id} running animations`).toBe(0);
    expect(s.hatAnim, s.id).toBe("none");
    expect(s.antennaAnim, s.id).toBe("none");
    expect(s.tipTransition, s.id).toBe("0.35s");
    expect(s.tipEasing, s.id).toBe(SPRING_COMPUTED);
  }
  expect(problems).toEqual([]);
});

test("hover/focus hat tip is transition-only, composes with state motion, works on small mascots, and does not trigger on touch", async ({ browser, baseURL }) => {
  const desktopCtx = await browser.newContext({ viewport: { width: 1280, height: 800 }, hasTouch: false });
  const page = await desktopCtx.newPage();
  const problems = watchProblems(page);
  await page.goto(`${baseURL}/web/fixtures/mascot.html`);
  await expect(page.locator("#live-foreman")).toBeVisible();

  const rad = (-9 * Math.PI) / 180;
  const expectedTip = [Math.cos(rad), Math.sin(rad), -Math.sin(rad), Math.cos(rad), 3 * Math.sin(rad), -3 * Math.cos(rad)];

  // With pointer elsewhere and no focus, .hat-tip is identity in every state and has 0.35s spring transition.
  await page.mouse.move(1, 1);
  for (const expr of ["neutral", "focused", "happy", "confused", "sleepy", "determined"]) {
    await page.evaluate((e) => window.__mascot.setState(document.getElementById("live-foreman"), { expr: e }), expr);
    const tip = await page.evaluate(() => {
      const s = getComputedStyle(document.querySelector("#live-foreman .hat-tip"));
      return {
        transform: s.transform,
        transitionDuration: s.transitionDuration,
        transitionTimingFunction: s.transitionTimingFunction,
        animationName: s.animationName,
      };
    });
    expect(tip.transform, `rest transform for ${expr}`).toBe("none");
    expect(tip.transitionDuration).toBe("0.35s");
    expect(tip.transitionTimingFunction).toBe(SPRING_COMPUTED);
    expect(tip.animationName).toBe("none");
  }

  // Hover applies tip without changing .hat-g state animation; wait for spring transition to finish.
  await page.evaluate(() => window.__mascot.setState(document.getElementById("live-foreman"), { expr: "focused" }));
  await page.locator("#live-foreman").hover();
  await waitTransitionsSettled(page, "#live-foreman .hat-tip");

  const hovered = await page.evaluate(() => ({
    tipTransform: getComputedStyle(document.querySelector("#live-foreman .hat-tip")).transform,
    hatAnim: getComputedStyle(document.querySelector("#live-foreman .hat-g")).animationName,
    allAnimNames: document.getAnimations().map((a) => a.animationName),
  }));
  const hoverM = parseMatrix(hovered.tipTransform);
  for (let i = 0; i < 6; i += 1) expect(hoverM[i]).toBeCloseTo(expectedTip[i], 2);
  expect(hovered.hatAnim).toBe("hat-tilt");
  expect(hovered.allAnimNames).not.toContain("hat-tip");

  // Moving pointer away returns tip to identity.
  await page.mouse.move(1, 1);
  await waitTransitionsSettled(page, "#live-foreman .hat-tip");
  expect(await page.evaluate(() => getComputedStyle(document.querySelector("#live-foreman .hat-tip")).transform)).toBe("none");

  // Keyboard focus (:focus-visible) applies the same tip; blur returns to identity.
  await page.locator("#focus-park").focus();
  await page.keyboard.press("Tab");
  expect(await page.evaluate(() => document.activeElement?.id)).toBe("live-foreman");
  await waitTransitionsSettled(page, "#live-foreman .hat-tip");
  const focusM = parseMatrix(await page.evaluate(() => getComputedStyle(document.querySelector("#live-foreman .hat-tip")).transform));
  for (let i = 0; i < 6; i += 1) expect(focusM[i]).toBeCloseTo(expectedTip[i], 2);

  await page.evaluate(() => document.getElementById("live-foreman").blur());
  await waitTransitionsSettled(page, "#live-foreman .hat-tip");
  expect(await page.evaluate(() => getComputedStyle(document.querySelector("#live-foreman .hat-tip")).transform)).toBe("none");

  // Small mascot (28px) still performs hover tip while keeping no per-state hat animation.
  await page.locator("#sm28-foreman").hover();
  await waitTransitionsSettled(page, "#sm28-foreman .hat-tip");
  const smHover = await page.evaluate(() => ({
    tip: getComputedStyle(document.querySelector("#sm28-foreman .hat-tip")).transform,
    hatAnim: getComputedStyle(document.querySelector("#sm28-foreman .hat-g")).animationName,
  }));
  const smHoverM = parseMatrix(smHover.tip);
  for (let i = 0; i < 6; i += 1) expect(smHoverM[i]).toBeCloseTo(expectedTip[i], 2);
  expect(smHover.hatAnim).toBe("none");
  expect(problems).toEqual([]);
  await desktopCtx.close();

  // Touch context (hasTouch: true, isMobile: true -> (hover: none) matches): tap does not apply tip.
  const touchCtx = await browser.newContext({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });
  const touchPage = await touchCtx.newPage();
  const touchProblems = watchProblems(touchPage);
  await touchPage.goto(`${baseURL}/web/fixtures/mascot.html`);
  await expect(touchPage.locator("#live-foreman")).toBeVisible();
  expect(await touchPage.evaluate(() => window.matchMedia("(hover: hover)").matches)).toBe(false);
  await touchPage.locator("#live-foreman").tap();
  await touchPage.waitForTimeout(450);
  expect(await touchPage.evaluate(() => getComputedStyle(document.querySelector("#live-foreman .hat-tip")).transform)).toBe("none");
  expect(touchProblems).toEqual([]);
  await touchCtx.close();
});

test("prefers-reduced-motion turns all animations, transitions, and hover/focus tip off while state stays visible", async ({ page }) => {
  const problems = watchProblems(page);
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto("/web/fixtures/mascot.html");
  await expect(page.locator("#live-foreman")).toBeVisible();

  const states = [
    { expr: "neutral", chest: "idle", motion: null },
    { expr: "focused", chest: "running", motion: null },
    { expr: "neutral", chest: "running", motion: "running" },
    { expr: "happy", chest: "pass", motion: null },
    { expr: "confused", chest: "fail", motion: null },
    { expr: "determined", chest: "running", motion: null },
    { expr: "sleepy", chest: "idle", motion: null },
  ];

  for (const s of states) {
    await page.evaluate((st) => window.__mascot.setState(document.getElementById("live-foreman"), st), s);
    await waitTwoFrames(page);
    const info = await page.evaluate(() => {
      const el = document.getElementById("live-foreman");
      const anims = document.getAnimations().filter((a) => a.effect?.target && el.contains(a.effect.target));
      return {
        animCount: anims.length,
        hatAnim: getComputedStyle(el.querySelector(".hat-g")).animationName,
        hatTransform: getComputedStyle(el.querySelector(".hat-g")).transform,
        antennaAnim: getComputedStyle(el.querySelector(".antenna-tip")).animationName,
        tipTransition: getComputedStyle(el.querySelector(".hat-tip")).transitionDuration,
        arcOpacity: getComputedStyle(el.querySelector(".arc")).opacity,
        underOpacity: getComputedStyle(el.querySelector(".under")).opacity,
        checkOpacity: getComputedStyle(el.querySelector(".chest-check")).opacity,
        xOpacity: getComputedStyle(el.querySelector(".chest-x")).opacity,
        ringOpacity: getComputedStyle(el.querySelector(".chest-ring")).opacity,
      };
    });
    expect(info.animCount, `animations for ${s.motion || s.expr}`).toBe(0);
    expect(info.hatAnim).toBe("none");
    expect(info.hatTransform).toBe("none");
    expect(info.antennaAnim).toBe("none");
    expect(info.tipTransition).toBe("0s");
    if (s.expr === "happy") expect(info.arcOpacity).toBe("1");
    if (s.expr === "determined") expect(info.underOpacity).toBe("1");
    if (s.chest === "pass") expect(info.checkOpacity).toBe("1");
    if (s.chest === "fail") expect(info.xOpacity).toBe("1");
    if (s.chest === "running") expect(Number(info.ringOpacity)).toBeCloseTo(0.9, 2);
  }

  // Hover and keyboard focus also leave .hat-tip static under reduced motion.
  await page.locator("#live-foreman").hover();
  await waitTwoFrames(page);
  expect(await page.evaluate(() => getComputedStyle(document.querySelector("#live-foreman .hat-tip")).transform)).toBe("none");
  await page.mouse.move(1, 1);
  await page.locator("#focus-park").focus();
  await page.keyboard.press("Tab");
  await waitTwoFrames(page);
  expect(await page.evaluate(() => getComputedStyle(document.querySelector("#live-foreman .hat-tip")).transform)).toBe("none");
  expect(problems).toEqual([]);
});

test("390px viewport: no horizontal scroll, 200px foreman scales down, hat extrema stay inside viewport", async ({ browser, baseURL }) => {
  const ctx = await browser.newContext({ viewport: { width: 390, height: 844 } });
  const page = await ctx.newPage();
  const problems = watchProblems(page);
  await page.goto(`${baseURL}/web/fixtures/mascot.html`);
  await expect(page.locator("#live-foreman")).toBeVisible();
  await expect(page.locator("#scaled-foreman")).toBeVisible();

  const scaledWidths = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    liveW: document.getElementById("live-foreman").getBoundingClientRect().width,
    scaledW: document.getElementById("scaled-foreman").getBoundingClientRect().width,
    narrowW: document.getElementById("narrow-box").getBoundingClientRect().width,
  }));
  expect(scaledWidths.scrollWidth).toBeLessThanOrEqual(390);
  expect(scaledWidths.liveW).toBeCloseTo(200, 0);
  expect(scaledWidths.scaledW).toBeCloseTo(scaledWidths.narrowW, 0);
  expect(scaledWidths.scaledW).toBeCloseTo(140, 0);

  const extrema = [
    { expr: "neutral", motion: null, anim: "hat-settle", t: 3200 },
    { expr: "focused", motion: null, anim: "hat-tilt", t: 300 },
    { expr: "neutral", motion: "running", anim: "hat-nod", t: 800 },
    { expr: "happy", motion: null, anim: "hat-pop", t: 0.78 * 3600 },
    { expr: "confused", motion: null, anim: "hat-slump", t: 0.4 * 4800 },
    { expr: "determined", motion: null, anim: "hat-tug", t: 0.7 * 3000 },
    { expr: "sleepy", motion: null, anim: "hat-slide", t: 0.7 * 8000 },
  ];

  for (const ex of extrema) {
    await page.evaluate((st) => window.__mascot.setState(document.getElementById("live-foreman"), { expr: st.expr, motion: st.motion }), ex);
    await waitTwoFrames(page);
    const box = await page.evaluate((st) => {
      const hat = document.querySelector("#live-foreman .hat-g");
      const anim = document.getAnimations().find((a) => a.effect?.target === hat && a.animationName === st.anim);
      if (anim) {
        anim.pause();
        anim.currentTime = st.t;
      }
      const r = hat.getBoundingClientRect();
      return {
        foundAnim: Boolean(anim),
        left: r.left,
        right: r.right,
        top: r.top,
        bottom: r.bottom,
        scrollWidth: document.documentElement.scrollWidth,
      };
    }, ex);
    expect(box.foundAnim, `missing animation ${ex.anim}`).toBe(true);
    expect(box.left, `${ex.anim} left`).toBeGreaterThanOrEqual(0);
    expect(box.right, `${ex.anim} right`).toBeLessThanOrEqual(390);
    expect(box.top, `${ex.anim} top`).toBeGreaterThanOrEqual(0);
    expect(box.bottom, `${ex.anim} bottom`).toBeLessThanOrEqual(844);
    expect(box.scrollWidth, `${ex.anim} scrollWidth`).toBeLessThanOrEqual(390);
  }
  expect(problems).toEqual([]);
  await ctx.close();
});

test.describe("through robocoder serve", () => {
  let proc;
  let origin;

  test.beforeAll(async () => {
    proc = spawn(python, ["-m", "robocoder.cli", "serve", "--port", "0"], {
      cwd: repo,
      env: { ...process.env, PYTHONPATH: repo },
      stdio: ["ignore", "pipe", "pipe"],
    });
    origin = await new Promise((ok, fail) => {
      let out = "";
      const timer = setTimeout(() => fail(new Error("serve did not start: " + out)), 30000);
      proc.on("exit", (c) => fail(new Error("serve exited " + c + ": " + out)));
      for (const s of [proc.stdout, proc.stderr]) {
        s.on("data", (d) => {
          out += d;
          const m = out.match(/http:\/\/127\.0\.0\.1:(\d+)\//);
          if (m) { clearTimeout(timer); ok(`http://127.0.0.1:${m[1]}`); }
        });
      }
    });
  });

  test.afterAll(() => proc?.kill());

  test("mascot fixture and mascot.css load under robocoder serve with strict CSP and zero console errors", async ({ page, request }) => {
    const cssResp = await request.get(`${origin}/web/mascot.css`);
    expect(cssResp.status()).toBe(200);
    expect(cssResp.headers()["content-type"]).toContain("text/css");
    const cssCsp = cssResp.headers()["content-security-policy"] || "";
    expect(cssCsp).toContain("style-src 'self'");
    expect(cssCsp).toContain("script-src 'self'");
    expect(cssCsp).not.toContain("unsafe-inline");

    const htmlResp = await request.get(`${origin}/web/fixtures/mascot.html`);
    expect(htmlResp.status()).toBe(200);
    const htmlCsp = htmlResp.headers()["content-security-policy"] || "";
    expect(htmlCsp).toContain("style-src 'self'");
    expect(htmlCsp).toContain("script-src 'self'");
    expect(htmlCsp).not.toContain("unsafe-inline");

    const problems = watchProblems(page);
    page.on("requestfailed", (r) => problems.push("failed " + r.url()));
    page.on("response", (r) => { if (r.status() >= 400) problems.push(`http ${r.status()} ${r.url()}`); });

    await page.goto(`${origin}/web/fixtures/mascot.html`);
    await expect(page.locator("#live-foreman")).toBeVisible();
    const applied = await page.evaluate(() => ({
      hatAnim: getComputedStyle(document.querySelector("#live-foreman .hat-g")).animationName,
      tipDur: getComputedStyle(document.querySelector("#live-foreman .hat-tip")).transitionDuration,
    }));
    expect(applied.hatAnim).toBe("hat-settle");
    expect(applied.tipDur).toBe("0.35s");
    expect(await page.locator(".foreman[style], .foreman *[style]").count()).toBe(0);
    expect(problems).toEqual([]);
  });
});
