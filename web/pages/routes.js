// Central route table for the web-first shell (docs/WEB_FIRST.md section 3 & W0a).
// Later page slices register by editing only this file (adding `load: () => import("./<page>.js")`)
// and their own page module under web/pages/, without touching workbench.js or app.js.

import { show as showScene } from "../scenes3d.js";

export const NAV_ENTRIES = [
  { id: "nav-runs", nav: "runs", href: "#/", label: "Runs" },
  { id: "nav-leaderboard", nav: "leaderboard", href: "#/leaderboard", label: "Leaderboard" },
  { id: "nav-tasks", nav: "tasks", href: "#/tasks", label: "Tasks" },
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
      body: "This page will offer a demo run that needs no API key. Until then, start a run with your own model and key, or view the saved runs.",
      needsServer: true,
      actionHref: "#/new",
      actionLabel: "Start a run",
      secondaryHref: "#/",
      secondaryLabel: "View saved runs",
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
      body: "This page will list live and queued runs, evaluations, audits and regrades. Until then, a run you start from New run shows its progress on its own page.",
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
      body: "This page will show the job's status, progress and stop control. Until then, a run you start from New run shows them on its own page.",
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
      body: "This page will turn a plain-English goal into a custom task. Until then, use the robocoder spec draft command.",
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
      scene: { name: "inspect", poster: "scenes/cartpole.png" },
      heading: "Tasks",
      body: "This page will list built-in and custom tasks. Until then, the leaderboard shows results by task.",
      actionHref: "#/leaderboard",
      actionLabel: "View leaderboard",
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
      body: "This page will evaluate a controller.py you paste or upload. Until then, use the robocoder eval command.",
      needsServer: true,
      actionHref: "#/leaderboard",
      actionLabel: "View leaderboard",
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
      body: "This page will preview and run the suites in suites/*.toml. Until then, use the robocoder suite command.",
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
      body: "This page will run verification, replay, grader audits, leak scans and regrades. Until then, use the robocoder verify, replay, audit, leak-audit and regrade commands.",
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
      body: "This page will check agents, the environment lock, the sandbox jail and the held-out salt. Until then, the robocoder agents, env-check and heldout-salt commands cover all but the jail.",
      needsServer: true,
      actionHref: "#/",
      actionLabel: "Back to runs",
    },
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
  if (/^\/play(\/|$)/.test(path)) return { name: "runs", id: null, params, path, match: null, entry: fallback, title: fallback.title }; // old links
  return { name: "runs", id: null, params, path, match: null, entry: { ...fallback, nav: null }, title: "Page not found — robocoder", notFound: true };
}

export function renderNotFound({ el, app, figure }) {
  app.replaceChildren(el("section", { class: "card solo", id: "not-found" },
    figure("confused", "fail", 120),
    el("h1", {}, "Page not found"),
    el("p", { class: "wf-placeholder-body" }, "There is nothing at this address."),
    el("a", { class: "btn", href: "#/" }, "Back to runs")));
}

// `sessionInfo` (web/workbench.js) is null when the page is not served by `robocoder serve`.
export function renderPlaceholder(ctx, parsed, sessionInfo) {
  const { el } = ctx;
  const p = parsed.entry.placeholder;
  const heading = typeof p.heading === "function" ? p.heading(parsed) : p.heading;
  // The 3D scene has a foreman of its own; pages.css hides the 2D one while it shows.
  const scene = p.scene && el("div", { class: "scene3d with-foreman", "aria-hidden": "true" }, el("img", { src: p.scene.poster, alt: "" }));
  const kids = [
    ctx.figure("neutral", "idle", 120),
    ...(scene ? [scene] : []),
    el("h1", {}, heading),
    el("p", { class: "wf-placeholder-body" }, p.body),
  ];
  const actions = el("div", { class: "wf-actions" },
    el("a", { class: "btn primary", href: p.actionHref }, p.actionLabel),
    p.secondaryHref ? el("a", { class: "btn", href: p.secondaryHref }, p.secondaryLabel) : null,
  );
  kids.push(actions);
  ctx.app.replaceChildren(el("section", { class: "card solo wf-placeholder", "data-route": parsed.name }, ...kids));
  if (scene) showScene(scene, p.scene.name);
  if (p.needsServer) {
    sessionInfo().then((sess) => {
      if (!sess) actions.before(el("p", { class: "notice wf-serve-note" }, "Interactive actions on this page require ", el("code", {}, "robocoder serve"), "."));
    });
  }
}
