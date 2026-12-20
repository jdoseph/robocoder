// Central route table for the web-first shell (docs/WEB_FIRST.md section 3 & W0a).
// Later page slices register by editing only this file (adding `load: () => import("./<page>.js")`)
// and their own page module under web/pages/, without touching workbench.js or app.js.

export const NAV_ENTRIES = [
  { id: "nav-runs", nav: "runs", href: "#/", label: "Runs" },
  { id: "nav-leaderboard", nav: "leaderboard", href: "#/leaderboard", label: "Leaderboard" },
  { id: "play-link", nav: "tasks", href: "#/play", label: "Tasks" },
];

export const ROUTES = [
  {
    name: "start",
    pattern: /^\/start\/?$/,
    nav: null,
    title: "First run — robocoder",
    load: null,
    placeholder: {
      heading: "First run",
      body: "Try a demo run with no API key, or launch a run with your own model.",
      actionHref: "#/new",
      actionLabel: "Start a run",
      secondaryHref: "#/play",
      secondaryLabel: "Open the Playground preview",
    },
  },
  {
    name: "run",
    pattern: /^\/run\/(.+?)\/?$/,
    nav: "runs",
    title: ({ id }) => `${id === "live" ? "Live run" : id} — robocoder`,
    load: null,
  },
  {
    name: "new",
    pattern: /^\/new\/?$/,
    nav: null,
    title: "New run — robocoder",
    load: () => import("./new.js"),
  },
  {
    name: "jobs",
    pattern: /^\/jobs\/?$/,
    nav: null,
    title: "Jobs — robocoder",
    load: null,
    placeholder: {
      heading: "Jobs",
      body: "No jobs yet. Queue and follow live runs, evaluations, audits and regrades here.",
      needsServer: true,
      actionHref: "#/new",
      actionLabel: "New run",
    },
  },
  {
    name: "job",
    pattern: /^\/job\/(.+?)\/?$/,
    nav: null,
    title: ({ id }) => `Job ${id} — robocoder`,
    load: null,
    placeholder: {
      heading: ({ id }) => `Job ${id}`,
      body: "Live job status, progress and stop controls will appear here.",
      needsServer: true,
      actionHref: "#/jobs",
      actionLabel: "Back to jobs",
    },
  },
  {
    name: "tasks-new",
    pattern: /^\/tasks\/new\/?$/,
    nav: "tasks",
    title: "New task — robocoder",
    load: null,
    placeholder: {
      heading: "New task",
      body: "Describe a task in plain English, preview the check in words and confirm to save a custom spec.",
      needsServer: true,
      actionHref: "#/tasks",
      actionLabel: "Back to tasks",
    },
  },
  {
    name: "tasks",
    pattern: /^\/tasks\/?$/,
    nav: "tasks",
    title: "Tasks — robocoder",
    load: null,
    placeholder: {
      heading: "Tasks",
      body: "Browse built-in and custom tasks, or preview saved runs in the Playground.",
      actionHref: "#/play",
      actionLabel: "Open the Playground preview",
      secondaryHref: "#/tasks/new",
      secondaryLabel: "Create a task",
    },
  },
  {
    name: "eval",
    pattern: /^\/eval\/?$/,
    nav: null,
    title: "Try a controller — robocoder",
    load: null,
    placeholder: {
      heading: "Try a controller",
      body: "Paste or upload controller.py, pick a task and seeds, and evaluate it in the sandbox.",
      needsServer: true,
      actionHref: "#/play",
      actionLabel: "Open the Playground preview",
    },
  },
  {
    name: "suites",
    pattern: /^\/suites\/?$/,
    nav: null,
    title: "Suites — robocoder",
    load: null,
    placeholder: {
      heading: "Suites",
      body: "Pick a suite from suites/*.toml to preview a dry run or resume a benchmark suite.",
      needsServer: true,
      actionHref: "#/leaderboard",
      actionLabel: "View leaderboard",
    },
  },
  {
    name: "leaderboard",
    pattern: /^\/leaderboard\/?$/,
    nav: "leaderboard",
    title: "Leaderboard — robocoder",
    load: null,
  },
  {
    name: "integrity",
    pattern: /^\/integrity\/?$/,
    nav: null,
    title: "Integrity — robocoder",
    load: null,
    placeholder: {
      heading: "Integrity",
      body: "Run full verification, deterministic replay, grader audits, leak scans and regrades.",
      needsServer: true,
      actionHref: "#/leaderboard",
      actionLabel: "View leaderboard",
    },
  },
  {
    name: "settings",
    pattern: /^\/settings\/?$/,
    nav: null,
    title: "Setup and health — robocoder",
    load: null,
    placeholder: {
      heading: "Setup and health",
      body: "Check agents on PATH, environment lock, sandbox jail and held-out salt status.",
      needsServer: true,
      actionHref: "#/",
      actionLabel: "Back to runs",
    },
  },
  {
    name: "play",
    pattern: /^\/play(?:\/.*)?$/,
    nav: "tasks",
    title: "Playground preview — robocoder",
    load: null,
  },
  {
    name: "details",
    pattern: /^\/details(?:\/run\/(.+?))?\/?$/,
    nav: null,
    title: ({ id }) => (id ? `Run ${id} — robocoder` : "Details — robocoder"),
    load: null,
  },
  {
    name: "runs",
    pattern: /^\/?$/,
    nav: "runs",
    title: "Runs — robocoder",
    load: null,
  },
];

const dec = (s) => { try { return decodeURIComponent(s); } catch { return s; } };

export function parseHash(hash) {
  const raw = String(hash ?? "").replace(/^#/, "");
  const qi = raw.indexOf("?");
  const path = qi >= 0 ? raw.slice(0, qi) : raw;
  const params = new URLSearchParams(qi >= 0 ? raw.slice(qi + 1) : "");
  for (const entry of ROUTES) {
    const match = path.match(entry.pattern);
    if (match) {
      const id = match[1] != null ? dec(match[1]) : null;
      const title = typeof entry.title === "function" ? entry.title({ id, params, match, path }) : entry.title;
      return { name: entry.name, id, params, path, match, entry, title };
    }
  }
  const fallback = ROUTES.find((r) => r.name === "runs");
  return { name: "runs", id: null, params, path, match: null, entry: fallback, title: fallback.title };
}

export function renderPlaceholder(ctx, parsed) {
  const { el } = ctx;
  const p = parsed.entry.placeholder;
  const heading = typeof p.heading === "function" ? p.heading(parsed) : p.heading;
  const kids = [
    el("h1", {}, heading),
    el("p", { class: "wf-placeholder-body" }, p.body),
  ];
  if (p.needsServer) {
    kids.push(el("p", { class: "notice wf-serve-note" }, "Interactive actions on this page require ", el("code", {}, "robocoder serve"), "."));
  }
  const actions = el("div", { class: "wf-actions" },
    el("a", { class: "btn primary", href: p.actionHref }, p.actionLabel),
    p.secondaryHref ? el("a", { class: "btn", href: p.secondaryHref }, p.secondaryLabel) : null,
  );
  kids.push(actions);
  ctx.app.replaceChildren(el("section", { class: "card solo wf-placeholder", "data-route": parsed.name }, ...kids));
}
