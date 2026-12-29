// A run this tab started, on attempt 1, without a server.
export async function liveRun(page) {
  const id = "a".repeat(48);
  await page.addInitScript((run) => {
    if (location.protocol === "about:") return; // no storage there
    sessionStorage.setItem("robocoder.live", JSON.stringify([{ id: run, token: "tok" }]));
    window.EventSource = class {
      constructor() { this.on = {}; this.readyState = 1; window.stream = this; }
      addEventListener(type, f) { this.on[type] = f; }
      close() { this.readyState = 2; }
    };
  }, id);
  await page.route("**/api/session", (r) => r.fulfill({ json: { csrf: "c", tasks: ["acrobot_swingup"], providers: ["anthropic"] } }));
  await page.route(`**/api/runs/${id}`, (r) => r.fulfill({ json: { run_id: id, kind: "run", status: "running", position: null, task: "acrobot_swingup", tasks: ["acrobot_swingup"], trials: 1,
    provider: "http-anthropic", model: "claude-haiku-5-5", max_attempts: 5, error: null, summary: null, events: 1, last_event_id: 1 } }));
}
export const attempt1 = (page) => page.evaluate(() => {
  const send = (type, d) => window.stream.on[type]?.({ data: JSON.stringify({ type, ...d }) });
  send("run_started", { task: "acrobot_swingup", agent: "http-anthropic", model: "claude-haiku-5-5", max_attempts: 5 });
  send("attempt_started", { attempt: 1 });
});
