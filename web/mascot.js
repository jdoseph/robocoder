// Shared foreman SVG mascot component (docs/MASCOT.md).
// Built with createElementNS + setAttribute only (no innerHTML, no inline styles).

const SVG_NS = "http://www.w3.org/2000/svg";
const EXPRS = new Set(["neutral", "focused", "happy", "confused", "sleepy", "determined"]);
const CHESTS = new Set(["idle", "running", "pass", "fail"]);
const MOTIONS = new Set(["idle", "thinking", "running", "pass", "fail", "retry", "sleepy"]);
const customLabels = new WeakSet();

function normExpr(value) {
  return EXPRS.has(value) ? value : "neutral";
}

function normChest(value) {
  return CHESTS.has(value) ? value : "idle";
}

function normMotion(value) {
  return MOTIONS.has(value) ? value : null;
}

function defaultLabel(expr, chest) {
  return chest !== "idle" ? `foreman, ${expr}, ${chest}` : `foreman, ${expr}`;
}

function svgEl(doc, tag, attrs, children = []) {
  const node = doc.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v !== undefined && v !== null) node.setAttribute(k, String(v));
  }
  for (const child of children) node.append(child);
  return node;
}

export function foreman(opts = {}) {
  const { expr = "neutral", chest = "idle", motion, size, label, loops } = opts || {};
  const doc = globalThis.document;
  const e = normExpr(expr);
  const c = normChest(chest);
  const m = normMotion(motion);
  const hasSize = typeof size === "number" && Number.isFinite(size) && size > 0;
  const isSmall = hasSize && size <= 40;
  const enableLoops = loops !== undefined ? Boolean(loops) : !isSmall;

  const classes = ["foreman", enableLoops ? "idle-blink" : "no-loops"];
  if (isSmall) classes.push("foreman-sm");

  const attrs = {
    class: classes.join(" "),
    viewBox: "0 0 240 220",
    overflow: "visible",
    "data-expr": e,
    "data-chest": c,
  };
  if (m !== null) attrs["data-motion"] = m;
  if (hasSize) attrs.width = size;

  const hasCustomLabel = typeof label === "string" && label.trim().length > 0;
  if (label === false) {
    attrs["aria-hidden"] = "true";
  } else {
    attrs.role = "img";
    attrs["aria-label"] = hasCustomLabel ? label : defaultLabel(e, c);
    attrs.tabindex = "0";
  }

  const svg = svgEl(doc, "svg", attrs, [
    svgEl(doc, "rect", { class: "rim", x: 30, y: 66, width: 180, height: 140, rx: 46 }),
    svgEl(doc, "rect", { class: "screen", x: 46, y: 80, width: 148, height: 104, rx: 34 }),
    svgEl(doc, "g", { class: "gaze" }, [
      svgEl(doc, "g", { class: "eye-l" }, [
        svgEl(doc, "rect", { class: "eye", x: 76, y: 122, width: 30, height: 16, rx: 8 }),
      ]),
      svgEl(doc, "g", { class: "eye-r" }, [
        svgEl(doc, "rect", { class: "eye", x: 134, y: 122, width: 30, height: 16, rx: 8 }),
      ]),
      svgEl(doc, "path", { class: "arc", d: "M76 134 Q91 116 106 134" }),
      svgEl(doc, "path", { class: "arc", d: "M134 134 Q149 116 164 134" }),
      svgEl(doc, "path", { class: "under", d: "M78 148 L104 148" }),
      svgEl(doc, "path", { class: "under", d: "M136 148 L162 148" }),
    ]),
    svgEl(doc, "g", { class: "hat-tip" }, [
      svgEl(doc, "g", { class: "hat-g" }, [
        svgEl(doc, "path", { class: "hat", d: "M52 62 C52 20 188 20 188 62 L196 70 C196 76 44 76 44 70 Z" }),
        svgEl(doc, "rect", { class: "hat", x: 126, y: 12, width: 10, height: 16, rx: 3, transform: "rotate(18 131 20)" }),
        svgEl(doc, "rect", { class: "hat", x: 132, y: 4, width: 26, height: 14, rx: 7, transform: "rotate(18 145 11)" }),
        svgEl(doc, "rect", { class: "antenna-tip", x: 132, y: 4, width: 26, height: 14, rx: 7, transform: "rotate(18 145 11)" }),
      ]),
    ]),
    svgEl(doc, "circle", { class: "chest-ring", cx: 120, cy: 196, r: 9 }),
    svgEl(doc, "circle", { class: "chest", cx: 120, cy: 196, r: 8 }),
    svgEl(doc, "path", { class: "chest-check", d: "M115.5 196 L119 199.5 L125 192.5" }),
    svgEl(doc, "path", { class: "chest-x", d: "M116.5 192.5 L123.5 199.5 M123.5 192.5 L116.5 199.5" }),
  ]);
  if (hasCustomLabel) customLabels.add(svg);
  return svg;
}

export function setState(node, state = {}) {
  if (!node || !state) return node;
  if (state.expr !== undefined) node.setAttribute("data-expr", normExpr(state.expr));
  if (state.chest !== undefined) node.setAttribute("data-chest", normChest(state.chest));
  if (state.motion !== undefined) {
    const m = normMotion(state.motion);
    if (m !== null) node.setAttribute("data-motion", m);
    else node.removeAttribute("data-motion");
  } else if (state.expr !== undefined) {
    node.removeAttribute("data-motion");
  }
  if (node.getAttribute("aria-hidden") !== "true") {
    if (state.label !== undefined) {
      if (typeof state.label === "string" && state.label.trim()) {
        node.setAttribute("aria-label", state.label);
        customLabels.add(node);
      }
    } else if (!customLabels.has(node) && (state.expr !== undefined || state.chest !== undefined)) {
      const e = normExpr(node.getAttribute("data-expr"));
      const c = normChest(node.getAttribute("data-chest"));
      node.setAttribute("aria-label", defaultLabel(e, c));
    }
  }
  return node;
}

// Run viewer state (one normalized run: {status, attempts}) -> foreman state. Anything unknown is neutral/idle.
export function runState(cur) {
  const status = cur?.status ?? (cur?.solved === true ? "solved" : cur?.solved === false ? "out" : null);
  const failed = { out: "run failed", error: "run stopped early", cancelled: "run stopped" };
  if (status === "solved") return { expr: "happy", chest: "pass", label: "foreman, run passed" };
  if (Object.hasOwn(failed, status)) return { expr: "confused", chest: "fail", label: `foreman, ${failed[status]}` };
  if (status !== "running") return { expr: "neutral", chest: "idle", label: "foreman, idle" };
  // a second attempt only starts after the one before it failed
  return cur.attempts?.length > 1 ? { expr: "determined", chest: "running", label: "foreman, retrying" }
    : { expr: "focused", chest: "running", label: "foreman, run running" };
}
