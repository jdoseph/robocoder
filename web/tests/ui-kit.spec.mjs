import { test, expect } from "@playwright/test";
import { spawn } from "node:child_process";
import { resolve } from "node:path";

const FIXTURE = "/web/fixtures/ui-kit.html";

function watch(page) {
  const errs = [];
  page.on("console", (m) => { if (m.type() === "error") errs.push(`console: ${m.text()}`); });
  page.on("pageerror", (e) => errs.push(`pageerror: ${e}`));
  page.on("requestfailed", (r) => errs.push(`failed: ${r.url()}`));
  return errs;
}

async function assertKitBehavior(page, url, vp) {
  await page.setViewportSize(vp);
  const errs = watch(page);
  await page.goto(url);

  // Zero inline style attributes anywhere on the page (strict CSP / W0b acceptance).
  await expect(page.locator("[style]")).toHaveCount(0);

  // 1. emptyState(): heading, body, server notice, primary action works via keyboard.
  await expect(page.locator("#demo-empty h2")).toHaveText("No jobs yet");
  await expect(page.locator("#demo-empty")).toContainText("robocoder serve");
  await page.locator("#empty-primary").focus();
  await page.keyboard.press("Enter");
  await expect(page.locator("#empty-action-count")).toHaveText("1");

  // 2. errorSummary(): submitting invalid form focuses summary, links to bad fields, matches inline messages, no hash jump.
  await expect(page.locator("#demo-errors")).toBeHidden();
  await page.locator("#demo-submit").focus();
  await page.keyboard.press("Enter");
  const summary = page.locator("#demo-errors");
  await expect(summary).toBeVisible();
  await expect(summary).toHaveAttribute("role", "alert");
  await expect(summary).toBeFocused();
  const links = summary.locator("a");
  await expect(links).toHaveCount(2);
  await expect(links.nth(0)).toHaveAttribute("href", "#field-model");
  await expect(links.nth(0)).toHaveText("Enter a model name.");
  await expect(links.nth(1)).toHaveAttribute("href", "#field-key");
  await expect(links.nth(1)).toHaveText("Paste your API key.");

  // Inline messages match summary wording and bind via aria-invalid / aria-describedby (P7).
  await expect(page.locator("#field-model")).toHaveAttribute("aria-invalid", "true");
  await expect(page.locator("#field-model")).toHaveAttribute("aria-describedby", /\bfield-model-error\b/);
  await expect(page.locator("#field-model-error")).toHaveText("Enter a model name.");
  await expect(page.locator("#field-key")).toHaveAttribute("aria-invalid", "true");
  await expect(page.locator("#field-key")).toHaveAttribute("aria-describedby", /\bfield-key-error\b/);
  await expect(page.locator("#field-key-error")).toHaveText("Paste your API key.");

  // Keyboard-only path from error summary link moves focus directly to the field without changing hash.
  const hashBefore = await page.evaluate(() => location.hash);
  await page.keyboard.press("Tab");
  await expect(links.nth(0)).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.locator("#field-model")).toBeFocused();
  expect(await page.evaluate(() => location.hash)).toBe(hashBefore);

  // Submitting with secret filled but model missing keeps summary visible and never echoes the secret (P7).
  const SECRET = "sk-test-secret-canary-999";
  await page.locator("#field-key").fill(SECRET);
  await page.locator("#demo-submit").click();
  await expect(summary).toBeVisible();
  await expect(summary.locator("a")).toHaveCount(1);
  expect(await page.locator("body").textContent()).not.toContain(SECRET);

  // Fill both fields and resubmit: summary clears, aria-invalid and aria-describedby removed, secret never echoed.
  await page.locator("#field-model").fill("claude-test");
  await page.locator("#demo-submit").click();
  await expect(summary).toBeHidden();
  await expect(page.locator("#field-model")).not.toHaveAttribute("aria-invalid", "true");
  await expect(page.locator("#field-model")).not.toHaveAttribute("aria-describedby", /\bfield-model-error\b/);
  await expect(page.locator("#field-model-error")).toHaveCount(0);
  expect(await page.locator("body").textContent()).not.toContain(SECRET);

  // 3. statusLine(): role="status" updates text in place without stealing focus (P8).
  const status = page.locator("#demo-status");
  await expect(status).toHaveAttribute("role", "status");
  await expect(status).toContainText("Form accepted");
  const tick = page.locator("#btn-tick");
  await tick.focus();
  await page.keyboard.press("Enter");
  await expect(status).toContainText("Running attempt 1 of 5");
  await expect(status).toContainText("Evaluating seed 1 of 3");
  await expect(tick).toBeFocused(); // focus must not move on live status update

  // No horizontal overflow at this viewport and still zero inline styles after interactions.
  expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
  await expect(page.locator("[style]")).toHaveCount(0);
  expect(errs).toEqual([]);
}

test.describe("W0b UI kit under web/server.mjs", () => {
  for (const vp of [{ width: 1440, height: 900 }, { width: 390, height: 844 }]) {
    test(`emptyState, errorSummary, statusLine (${vp.width}px)`, async ({ page }) => {
      await assertKitBehavior(page, FIXTURE, vp);
    });
  }

  test("prefers-reduced-motion: reduce stops running status dot animation with zero console errors", async ({ page }) => {
    await page.emulateMedia({ reducedMotion: "reduce" });
    await assertKitBehavior(page, FIXTURE, { width: 390, height: 844 });
    const anim = await page.evaluate(() => getComputedStyle(document.querySelector("#demo-status .wf-status-dot")).animationName);
    expect(anim).toBe("none");
  });

  test("UI kit hardening: safeHref, el() CSP/booleans, errorSummary edge cases, statusLine null-safety", async ({ page }) => {
    const errs = watch(page);
    await page.goto(FIXTURE);
    const res = await page.evaluate(async () => {
      const { el, emptyState, errorSummary, statusLine } = await import("/web/pages/ui.js");

      // safeHref rejects control characters, tabs, schemes, and cross-origin URLs.
      const badHrefs = [
        "javascript:alert(1)",
        "java\tscript:alert(1)",
        "java\nscript:alert(1)",
        "\x01javascript:alert(1)",
        "data\t:text/html,hi",
        "\x00//evil.com",
        "/\t/evil.com",
        "https://evil.com/x",
      ];
      const badAnchorCounts = badHrefs.map((href) => emptyState({ action: { label: "Bad", href } }).querySelectorAll("a").length);
      const goodAnchorCount = emptyState({ action: { label: "Good", href: "#/tasks" }, secondary: { label: "Rel", href: "../index.html#/tasks" } }).querySelectorAll("a").length;

      // el() blocks case-variant style and on* attrs, handles boolean false, ignores false kids.
      const div = el("div", { STYLE: "color:red", onclick: "alert(1)", ONERROR: "alert(1)" });
      const btn = el("button", { type: "button", disabled: false, hidden: false, "aria-pressed": "false" }, false, "Go");

      // emptyState rejects plain-object fake Node slot.
      const fakeSlotEmpty = emptyState({ heading: null, slot: { nodeType: 1 } });

      // statusLine handles null text/detail and null options in setStatus.
      const st = statusLine({ text: null, detail: null });
      const stInitialText = st.textContent;
      st.setStatus("Done", null);
      const stAfterNullOpts = st.textContent;

      // errorSummary with Element root, duplicate fieldId, <label>-wrapped input, closed <details>, preserved hint aria-describedby, unrelated *-error node.
      const host = document.createElement("div");
      const form = document.createElement("form");
      const hint = document.createElement("span");
      hint.id = "wrap-hint";
      const label = document.createElement("label");
      label.textContent = "Wrapped ";
      const wrappedInput = document.createElement("input");
      wrappedInput.id = "wrap-field";
      wrappedInput.setAttribute("aria-describedby", "wrap-hint");
      label.append(wrappedInput);

      const unrelated = document.createElement("span");
      unrelated.id = "wrap-field-error";
      unrelated.textContent = "Keep me intact";

      const details = document.createElement("details");
      const advInput = document.createElement("input");
      advInput.id = "adv-field";
      details.append(document.createElement("summary"), advInput);

      const summary = errorSummary({ root: form });
      form.append(summary, label, hint, unrelated, details);
      host.append(form);
      document.body.append(host);

      summary.setErrors([
        { fieldId: "wrap-field", message: "First problem." },
        { fieldId: "wrap-field", message: "Second problem." },
        { fieldId: "adv-field", message: "Advanced required." },
      ], { focus: false });

      const inlineInLabel = label.querySelectorAll(".wf-field-error").length;
      const inlineAfterLabel = label.nextElementSibling?.classList.contains("wf-field-error") ? label.nextElementSibling.textContent : "";
      const unrelatedText = unrelated.textContent;
      const describedOnErr = wrappedInput.getAttribute("aria-describedby") || "";

      // Clicking link for field inside closed <details> opens <details> and focuses the field.
      const advLink = [...summary.querySelectorAll("a")].find((a) => a.textContent === "Advanced required.");
      advLink.click();
      const detailsOpened = details.open;
      const advFocused = document.activeElement === advInput;

      summary.clearErrors();
      const describedAfterClear = wrappedInput.getAttribute("aria-describedby") || "";
      const inlineAfterClear = form.querySelectorAll(".wf-field-error").length;
      host.remove();

      return {
        badAnchorCounts,
        goodAnchorCount,
        hasStyleAttr: div.hasAttribute("style"),
        hasOnclick: div.hasAttribute("onclick"),
        hasOnerror: div.hasAttribute("onerror"),
        btnDisabled: btn.disabled,
        btnHidden: btn.hidden,
        btnAriaPressed: btn.getAttribute("aria-pressed"),
        btnText: btn.textContent,
        fakeSlotText: fakeSlotEmpty.textContent,
        stInitialText,
        stAfterNullOpts,
        inlineInLabel,
        inlineAfterLabel,
        unrelatedText,
        describedOnErr,
        detailsOpened,
        advFocused,
        describedAfterClear,
        inlineAfterClear,
      };
    });

    expect(res.badAnchorCounts.every((c) => c === 0)).toBe(true);
    expect(res.goodAnchorCount).toBe(2);
    expect(res.hasStyleAttr).toBe(false);
    expect(res.hasOnclick).toBe(false);
    expect(res.hasOnerror).toBe(false);
    expect(res.btnDisabled).toBe(false);
    expect(res.btnHidden).toBe(false);
    expect(res.btnAriaPressed).toBe("false");
    expect(res.btnText).toBe("Go");
    expect(res.fakeSlotText).not.toContain("[object Object]");
    expect(res.fakeSlotText).not.toContain("null");
    expect(res.stInitialText).not.toContain("null");
    expect(res.stAfterNullOpts).toContain("Done");
    expect(res.inlineInLabel).toBe(0);
    expect(res.inlineAfterLabel).toContain("First problem.");
    expect(res.inlineAfterLabel).toContain("Second problem.");
    expect(res.unrelatedText).toBe("Keep me intact");
    expect(res.describedOnErr).toContain("wrap-hint");
    expect(res.detailsOpened).toBe(true);
    expect(res.advFocused).toBe(true);
    expect(res.describedAfterClear).toBe("wrap-hint");
    expect(res.inlineAfterClear).toBe(0);
    expect(errs).toEqual([]);
  });
});

test.describe("W0b UI kit under robocoder serve", () => {
  const python = process.env.ROBOCODER_PYTHON || "python3";
  const repo = resolve(import.meta.dirname, "..", "..");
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
      const timer = setTimeout(() => { proc.kill(); fail(new Error("serve did not start: " + out)); }, 20000);
      proc.on("exit", (c) => { clearTimeout(timer); fail(new Error("serve exited " + c + ": " + out)); });
      for (const s of [proc.stdout, proc.stderr]) s.on("data", (d) => {
        out += d;
        const m = out.match(/http:\/\/127\.0\.0\.1:(\d+)\//);
        if (m) { clearTimeout(timer); ok(`http://127.0.0.1:${m[1]}`); }
      });
    });
  });

  test.afterAll(() => proc?.kill());

  for (const vp of [{ width: 1440, height: 900 }, { width: 390, height: 844 }]) {
    test(`UI kit under robocoder serve with strict CSP (${vp.width}px, reduced motion)`, async ({ page }) => {
      await page.emulateMedia({ reducedMotion: "reduce" });
      await assertKitBehavior(page, `${origin}${FIXTURE}`, vp);
      const anim = await page.evaluate(() => getComputedStyle(document.querySelector("#demo-status .wf-status-dot")).animationName);
      expect(anim).toBe("none");
    });
  }
});
