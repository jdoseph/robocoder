import { test, expect } from "@playwright/test";

// Pure Node unit tests for web/mascot.js (no browser launched).
function makeFakeDocument() {
  function makeNode(ns, tag) {
    const attrs = new Map();
    const classes = new Set();
    const children = [];
    const syncClass = () => {
      if (classes.size) attrs.set("class", [...classes].join(" "));
      else attrs.delete("class");
    };
    const node = {
      namespaceURI: ns,
      tagName: tag,
      children,
      classList: {
        add(...names) { for (const n of names) if (n) classes.add(n); syncClass(); },
        remove(...names) { for (const n of names) classes.delete(n); syncClass(); },
        contains(n) { return classes.has(n); },
        toggle(n, force) {
          const on = force === undefined ? !classes.has(n) : Boolean(force);
          if (on) classes.add(n); else classes.delete(n);
          syncClass();
          return on;
        },
      },
      setAttribute(name, value) {
        const s = String(value);
        attrs.set(name, s);
        if (name === "class") {
          classes.clear();
          for (const part of s.trim().split(/\s+/)) if (part) classes.add(part);
        }
      },
      getAttribute(name) { return attrs.has(name) ? attrs.get(name) : null; },
      hasAttribute(name) { return attrs.has(name); },
      removeAttribute(name) {
        attrs.delete(name);
        if (name === "class") classes.clear();
      },
      append(...nodes) { children.push(...nodes); },
      appendChild(child) { children.push(child); return child; },
    };
    return node;
  }
  return {
    createElementNS(ns, tag) { return makeNode(ns, tag); },
  };
}

function walk(node, fn) {
  fn(node);
  for (const child of node.children) walk(child, fn);
}

test.describe("mascot unit tests (Node, no browser)", () => {
  let prevDocument;

  test.beforeEach(() => {
    prevDocument = globalThis.document;
    globalThis.document = makeFakeDocument();
  });

  test.afterEach(() => {
    if (prevDocument === undefined) delete globalThis.document;
    else globalThis.document = prevDocument;
  });

  test("foreman({expr: 'nope'}) falls back to neutral", async () => {
    const { foreman } = await import("../mascot.js");
    const svg = foreman({ expr: "nope" });
    expect(svg.tagName).toBe("svg");
    expect(svg.namespaceURI).toBe("http://www.w3.org/2000/svg");
    expect(svg.classList.contains("foreman")).toBe(true);
    expect(svg.getAttribute("data-expr")).toBe("neutral");
    expect(svg.getAttribute("data-chest")).toBe("idle");
    expect(svg.getAttribute("role")).toBe("img");
    expect(svg.getAttribute("aria-label")).toBe("foreman, neutral");
  });

  test("invalid chest and motion fall back safely; setState updates attributes, auto-label, and clears stale motion", async () => {
    const { foreman, setState } = await import("../mascot.js");
    const svg = foreman({ expr: "happy", chest: "bogus", motion: "bogus" });
    expect(svg.getAttribute("data-expr")).toBe("happy");
    expect(svg.getAttribute("data-chest")).toBe("idle");
    expect(svg.hasAttribute("data-motion")).toBe(false);
    expect(svg.getAttribute("aria-label")).toBe("foreman, happy");

    setState(svg, { expr: "focused", chest: "running", motion: "running" });
    expect(svg.getAttribute("data-expr")).toBe("focused");
    expect(svg.getAttribute("data-chest")).toBe("running");
    expect(svg.getAttribute("data-motion")).toBe("running");
    expect(svg.getAttribute("aria-label")).toBe("foreman, focused, running");

    // Changing only chest preserves existing data-motion.
    setState(svg, { chest: "pass" });
    expect(svg.getAttribute("data-motion")).toBe("running");
    expect(svg.getAttribute("aria-label")).toBe("foreman, focused, pass");

    // Changing expr without motion clears stale data-motion so hat follows the new expr.
    setState(svg, { expr: "happy", chest: "pass" });
    expect(svg.getAttribute("data-expr")).toBe("happy");
    expect(svg.getAttribute("data-chest")).toBe("pass");
    expect(svg.hasAttribute("data-motion")).toBe(false);
    expect(svg.getAttribute("aria-label")).toBe("foreman, happy, pass");

    // Explicit invalid expr/chest fall back; motion: null clears data-motion.
    setState(svg, { expr: "nope", chest: "nope", motion: null });
    expect(svg.getAttribute("data-expr")).toBe("neutral");
    expect(svg.getAttribute("data-chest")).toBe("idle");
    expect(svg.hasAttribute("data-motion")).toBe(false);
    expect(svg.getAttribute("aria-label")).toBe("foreman, neutral");

    // Custom label is preserved across expr/chest updates until replaced.
    const custom = foreman({ expr: "focused", chest: "running", label: "custom foreman" });
    setState(custom, { expr: "happy", chest: "pass" });
    expect(custom.getAttribute("aria-label")).toBe("custom foreman");
    setState(custom, { label: "foreman, run passed" });
    expect(custom.getAttribute("aria-label")).toBe("foreman, run passed");
  });

  test("size, loops defaults for small mascots, decorative label:false, and zero inline style attributes", async () => {
    const { foreman, setState } = await import("../mascot.js");

    // Small mascots (<= 40px) default loops off and carry foreman-sm.
    const smallDefault = foreman({ expr: "focused", chest: "running", size: 28 });
    expect(smallDefault.getAttribute("width")).toBe("28");
    expect(smallDefault.classList.contains("foreman-sm")).toBe(true);
    expect(smallDefault.classList.contains("no-loops")).toBe(true);
    expect(smallDefault.classList.contains("idle-blink")).toBe(false);

    // Small mascot can explicitly opt into loops (e.g. Loading scan) while keeping foreman-sm.
    const smallOptIn = foreman({ expr: "focused", chest: "running", size: 28, loops: true });
    expect(smallOptIn.classList.contains("foreman-sm")).toBe(true);
    expect(smallOptIn.classList.contains("no-loops")).toBe(false);

    // Invalid size values are ignored cleanly.
    for (const badSize of [0, -10, NaN, Infinity, "40"]) {
      const n = foreman({ size: badSize });
      expect(n.hasAttribute("width")).toBe(false);
      expect(n.classList.contains("foreman-sm")).toBe(false);
    }

    // Decorative mode (label: false) sets aria-hidden="true" and omits role/aria-label/tabindex.
    const deco = foreman({ label: false, size: 28 });
    expect(deco.getAttribute("aria-hidden")).toBe("true");
    expect(deco.hasAttribute("role")).toBe(false);
    expect(deco.hasAttribute("aria-label")).toBe(false);
    expect(deco.hasAttribute("tabindex")).toBe(false);
    setState(deco, { expr: "happy", chest: "pass", label: "ignored" });
    expect(deco.hasAttribute("aria-label")).toBe(false);

    // Large foreman defaults loops on and never sets style="".
    const large = foreman({ size: 200 });
    expect(large.getAttribute("width")).toBe("200");
    expect(large.classList.contains("foreman-sm")).toBe(false);
    expect(large.classList.contains("idle-blink")).toBe(true);

    let count = 0;
    walk(large, (n) => {
      count += 1;
      expect(n.namespaceURI).toBe("http://www.w3.org/2000/svg");
      expect(n.hasAttribute("style")).toBe(false);
    });
    expect(count).toBeGreaterThan(10);
  });

  test("runState maps solved, failed, stopped, running, retrying, and invalid runs", async () => {
    const { foreman, setState, runState } = await import("../mascot.js");
    expect(typeof runState).toBe("function");

    // Solved run
    expect(runState({ status: "solved", attempts: [{ attempt: 1, state: "pass" }] })).toEqual({
      expr: "happy",
      chest: "pass",
      label: "foreman, run passed",
    });
    expect(runState({ solved: true })).toEqual({
      expr: "happy",
      chest: "pass",
      label: "foreman, run passed",
    });

    // Out-of-attempts / failed / error / cancelled runs
    expect(runState({ status: "out", attempts: [{ attempt: 1, state: "fail" }] })).toEqual({
      expr: "confused",
      chest: "fail",
      label: "foreman, run failed",
    });
    expect(runState({ solved: false })).toEqual({
      expr: "confused",
      chest: "fail",
      label: "foreman, run failed",
    });
    expect(runState({ status: "error", attempts: [] })).toEqual({
      expr: "confused",
      chest: "fail",
      label: "foreman, run stopped early",
    });
    expect(runState({ status: "cancelled", attempts: [{ attempt: 1, state: "run" }] })).toEqual({
      expr: "confused",
      chest: "fail",
      label: "foreman, run stopped",
    });

    // Live running: initial attempt (no prior fail, or fail before next attempt starts) -> focused
    expect(runState({ status: "running", attempts: [] })).toEqual({
      expr: "focused",
      chest: "running",
      label: "foreman, run running",
    });
    expect(runState({ status: "running", attempts: [{ attempt: 1, state: "run", passed: null }] })).toEqual({
      expr: "focused",
      chest: "running",
      label: "foreman, run running",
    });
    expect(runState({ status: "running", attempts: [{ attempt: 1, state: "fail", passed: false }] })).toEqual({
      expr: "focused",
      chest: "running",
      label: "foreman, run running",
    });

    // Live retrying: after an attempt fails and the next starts -> determined + running
    expect(runState({
      status: "running",
      attempts: [
        { attempt: 1, state: "fail", passed: false },
        { attempt: 2, state: "run", passed: null },
      ],
    })).toEqual({
      expr: "determined",
      chest: "running",
      label: "foreman, retrying",
    });
    expect(runState({
      status: "running",
      attempts: [
        { attempt: 1, passed: false },
        { attempt: 2, passed: null },
      ],
    })).toEqual({
      expr: "determined",
      chest: "running",
      label: "foreman, retrying",
    });
    // Multi-fail retry stays determined without flickering back to focused
    expect(runState({
      status: "running",
      attempts: [
        { attempt: 1, state: "fail", passed: false },
        { attempt: 2, state: "fail", passed: false },
      ],
    })).toEqual({
      expr: "determined",
      chest: "running",
      label: "foreman, retrying",
    });

    // Defensive fallback on missing/unknown shapes
    for (const bad of [null, undefined, {}, { status: "bogus" }]) {
      expect(runState(bad)).toEqual({
        expr: "neutral",
        chest: "idle",
        label: "foreman, idle",
      });
    }

    // Integrates cleanly with foreman() and setState()
    const fm = foreman({ ...runState({ status: "running", attempts: [] }), size: 56 });
    expect(fm.getAttribute("data-expr")).toBe("focused");
    expect(fm.getAttribute("data-chest")).toBe("running");
    expect(fm.getAttribute("aria-label")).toBe("foreman, run running");
    setState(fm, runState({ status: "solved", attempts: [{ attempt: 1, state: "pass" }] }));
    expect(fm.getAttribute("data-expr")).toBe("happy");
    expect(fm.getAttribute("data-chest")).toBe("pass");
    expect(fm.getAttribute("aria-label")).toBe("foreman, run passed");
  });
});
