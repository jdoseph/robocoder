// Shared UI kit for web-first pages (docs/WEB_FIRST.md section 1 & W0b).
// Safety: text nodes only (no innerHTML), no inline styles (strict CSP), same-origin/hash hrefs only.

const SAFE_HEADINGS = new Set(["h1", "h2", "h3"]);
const STATUS_KINDS = new Set(["idle", "running", "ok", "error"]);
let uidSeq = 0;
const nextId = (prefix) => `${prefix}-${++uidSeq}`;

function safeHref(raw) {
  if (typeof raw !== "string" || !raw) return null;
  const s = raw.trim();
  if (!s || s.includes("\\") || s.startsWith("//") || /^[a-z][a-z0-9+.-]*:/i.test(s)) return null;
  return s;
}

export function el(tag, attrs = {}, ...kids) {
  const n = document.createElement(tag);
  if (attrs && typeof attrs === "object") {
    for (const [k, v] of Object.entries(attrs)) {
      if (v === undefined || v === null || k === "style") continue;
      n.setAttribute(k, String(v));
    }
  }
  n.append(...kids.filter((k) => k != null));
  return n;
}

function makeAction(spec, primary) {
  if (!spec || typeof spec !== "object" || !spec.label) return null;
  const cls = primary ? "btn primary" : "btn";
  if (typeof spec.onClick === "function") {
    const btn = el("button", { type: "button", class: cls, id: spec.id }, String(spec.label));
    btn.addEventListener("click", spec.onClick);
    return btn;
  }
  const href = safeHref(spec.href);
  if (href) {
    return el("a", { class: cls, id: spec.id, href }, String(spec.label));
  }
  return null;
}

// P5: Empty states teach and offer the next action.
export function emptyState(opts = {}) {
  const {
    id,
    heading = "Nothing here yet.",
    headingTag = "h1",
    body = "",
    hint = "",
    needsServer = false,
    action = null,
    secondary = null,
    slot = null,
  } = opts || {};
  const tag = SAFE_HEADINGS.has(headingTag) ? headingTag : "h1";
  const kids = [];
  if (slot && typeof slot === "object" && "nodeType" in slot) {
    kids.push(el("div", { class: "wf-empty-slot" }, slot));
  }
  kids.push(el(tag, { class: "wf-empty-title" }, String(heading)));
  if (body) kids.push(el("p", { class: "wf-empty-body" }, String(body)));
  if (needsServer) {
    kids.push(el("p", { class: "notice wf-serve-note" }, "Interactive actions require ", el("code", {}, "robocoder serve"), "."));
  }
  if (hint) kids.push(el("p", { class: "muted wf-empty-hint" }, String(hint)));
  const a1 = makeAction(action, true);
  const a2 = makeAction(secondary, false);
  if (a1 || a2) {
    kids.push(el("div", { class: "wf-actions" }, a1, a2));
  }
  return el("section", { class: "card solo wf-empty", id }, ...kids);
}

function addDescribedBy(field, errId) {
  const cur = (field.getAttribute("aria-describedby") || "").split(/\s+/).filter(Boolean);
  if (!cur.includes(errId)) {
    cur.push(errId);
    field.setAttribute("aria-describedby", cur.join(" "));
  }
}

function removeDescribedBy(field, errId) {
  const cur = (field.getAttribute("aria-describedby") || "").split(/\s+/).filter((t) => t && t !== errId);
  if (cur.length) field.setAttribute("aria-describedby", cur.join(" "));
  else field.removeAttribute("aria-describedby");
}

// P7: Error summary plus matching inline field message; focuses summary, links focus fields without hash jumps.
export function errorSummary(opts = {}) {
  const {
    id,
    heading = "There is a problem",
    items = [],
    focus = false,
    inline = true,
    root = document,
  } = opts || {};

  const titleId = nextId("wf-err-title");
  const titleEl = el("h2", { class: "wf-error-summary-title", id: titleId }, String(heading));
  const listEl = el("ul", { class: "wf-error-summary-list" });
  const box = el("div", {
    class: "wf-error-summary",
    id,
    role: "alert",
    tabindex: "-1",
    "aria-labelledby": titleId,
    hidden: "",
  }, titleEl, listEl);

  const markedFields = new Set();

  const clearInline = () => {
    for (const fieldId of markedFields) {
      const errId = `${fieldId}-error`;
      const field = root.getElementById(fieldId);
      if (field) {
        field.removeAttribute("aria-invalid");
        removeDescribedBy(field, errId);
      }
      const msgEl = root.getElementById(errId);
      if (msgEl && msgEl.classList.contains("wf-field-error")) msgEl.remove();
    }
    markedFields.clear();
  };

  const clearErrors = () => {
    clearInline();
    listEl.replaceChildren();
    box.hidden = true;
    return box;
  };

  const setErrors = (nextItems = [], { focus: doFocus = true } = {}) => {
    clearInline();
    const valid = Array.isArray(nextItems)
      ? nextItems.filter((it) => it && typeof it === "object" && typeof it.message === "string" && it.message.trim().length > 0)
      : [];
    if (!valid.length) {
      listEl.replaceChildren();
      box.hidden = true;
      return box;
    }

    const nodes = valid.map((it) => {
      const msg = it.message.trim();
      const fieldId = typeof it.fieldId === "string" && it.fieldId.trim() ? it.fieldId.trim() : null;
      if (!fieldId) return el("li", {}, el("span", {}, msg));

      const link = el("a", { href: `#${fieldId}` }, msg);
      link.addEventListener("click", (e) => {
        e.preventDefault();
        const target = root.getElementById(fieldId);
        if (target && typeof target.focus === "function") {
          target.focus();
          if (typeof target.scrollIntoView === "function") target.scrollIntoView({ block: "nearest" });
        }
      });

      if (inline) {
        const field = root.getElementById(fieldId);
        if (field) {
          const errId = `${fieldId}-error`;
          field.setAttribute("aria-invalid", "true");
          addDescribedBy(field, errId);
          let errNode = root.getElementById(errId);
          if (!errNode) {
            errNode = el("p", { class: "wf-field-error", id: errId }, msg);
            field.insertAdjacentElement("afterend", errNode);
          } else {
            errNode.textContent = msg;
          }
          markedFields.add(fieldId);
        }
      }
      return el("li", {}, link);
    });

    listEl.replaceChildren(...nodes);
    box.hidden = false;
    if (doFocus) box.focus();
    return box;
  };

  box.setErrors = setErrors;
  box.clearErrors = clearErrors;
  if (Array.isArray(items) && items.length) {
    setErrors(items, { focus });
  }
  return box;
}

export function setErrors(summaryNode, items, opts) {
  return summaryNode && typeof summaryNode.setErrors === "function" ? summaryNode.setErrors(items, opts) : summaryNode;
}

export function clearErrors(summaryNode) {
  return summaryNode && typeof summaryNode.clearErrors === "function" ? summaryNode.clearErrors() : summaryNode;
}

// P1/P2/P8: Live status text in role="status" (or role="alert"); updates in place without moving focus.
export function statusLine(opts = {}) {
  const {
    id,
    text = "",
    detail = "",
    kind = "idle",
    alert = false,
  } = opts || {};

  const normKind = (k) => (STATUS_KINDS.has(k) ? k : "idle");
  const dot = el("span", { class: "wf-status-dot", "aria-hidden": "true" });
  const textEl = el("span", { class: "wf-status-text" }, String(text));
  const detailEl = el("span", { class: "wf-status-detail", ...(detail ? {} : { hidden: "" }) }, String(detail));
  const node = el("div", {
    class: "wf-status",
    id,
    role: alert ? "alert" : "status",
    "aria-live": alert ? "assertive" : "polite",
    "aria-atomic": "true",
    "data-kind": normKind(kind),
  }, dot, el("div", { class: "wf-status-body" }, textEl, detailEl));

  node.setStatus = (nextText, nextOpts = {}) => {
    textEl.textContent = String(nextText ?? "");
    if ("detail" in nextOpts) {
      const d = nextOpts.detail == null ? "" : String(nextOpts.detail);
      detailEl.textContent = d;
      detailEl.hidden = !d;
    }
    if ("kind" in nextOpts) {
      node.setAttribute("data-kind", normKind(nextOpts.kind));
    }
    return node;
  };

  node.clearStatus = () => {
    textEl.textContent = "";
    detailEl.textContent = "";
    detailEl.hidden = true;
    node.setAttribute("data-kind", "idle");
    return node;
  };

  return node;
}

export function setStatus(statusNode, text, opts) {
  return statusNode && typeof statusNode.setStatus === "function" ? statusNode.setStatus(text, opts) : statusNode;
}

export function clearStatus(statusNode) {
  return statusNode && typeof statusNode.clearStatus === "function" ? statusNode.clearStatus() : statusNode;
}
