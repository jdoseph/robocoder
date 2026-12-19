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
    expect(svg.getAttribute("aria-label")).toBeTruthy();
  });

  test("invalid chest and motion fall back safely; setState updates attributes", async () => {
    const { foreman, setState } = await import("../mascot.js");
    const svg = foreman({ expr: "happy", chest: "bogus", motion: "bogus" });
    expect(svg.getAttribute("data-expr")).toBe("happy");
    expect(svg.getAttribute("data-chest")).toBe("idle");
    expect(svg.hasAttribute("data-motion")).toBe(false);

    setState(svg, { expr: "focused", chest: "running", motion: "running" });
    expect(svg.getAttribute("data-expr")).toBe("focused");
    expect(svg.getAttribute("data-chest")).toBe("running");
    expect(svg.getAttribute("data-motion")).toBe("running");

    setState(svg, { expr: "nope", chest: "nope", motion: null });
    expect(svg.getAttribute("data-expr")).toBe("neutral");
    expect(svg.getAttribute("data-chest")).toBe("idle");
    expect(svg.hasAttribute("data-motion")).toBe(false);
  });

  test("size, loops, label, and zero inline style attributes", async () => {
    const { foreman } = await import("../mascot.js");
    const small = foreman({ expr: "sleepy", chest: "idle", size: 28, loops: false, label: "foreman, idle" });
    expect(small.getAttribute("width")).toBe("28");
    expect(small.classList.contains("foreman-sm")).toBe(true);
    expect(small.classList.contains("no-loops")).toBe(true);
    expect(small.classList.contains("idle-blink")).toBe(false);
    expect(small.getAttribute("aria-label")).toBe("foreman, idle");

    const large = foreman({ size: 200 });
    expect(large.getAttribute("width")).toBe("200");
    expect(large.classList.contains("foreman-sm")).toBe(false);
    expect(large.classList.contains("idle-blink")).toBe(true);

    // Every generated node uses SVG namespace and never sets style="".
    let count = 0;
    walk(large, (n) => {
      count += 1;
      expect(n.namespaceURI).toBe("http://www.w3.org/2000/svg");
      expect(n.hasAttribute("style")).toBe(false);
    });
    expect(count).toBeGreaterThan(10);
  });
});
