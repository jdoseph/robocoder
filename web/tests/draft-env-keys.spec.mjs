// Task builder (#/tasks/new) when `robocoder serve --use-env-keys` has a key of its own for some drafters.
import { test, expect } from "@playwright/test";

const KEY = "sk-ant-test-0123456789abcdefghij";
const HINT = "uses the server's key";
const HASH = "ab12cd34ef56" + "0".repeat(52);
const DRAFT = { valid: true, english: "Reach the point.", spec_hash: HASH, task_id: "custom_ab12cd34ef56", spec: { rig: "arm_reach" }, source: "llm", notes: [] };

async function open(page, env_keys) {
  const api = { sent: [], reply: { json: DRAFT }, session: { csrf: "tok", tasks: ["arm_reach"], providers: ["anthropic", "openai"], capabilities: { loopback: true }, env_keys } };
  await page.route("**/api/session", (r) => r.fulfill({ json: api.session }));
  await page.route("**/api/menagerie", (r) => r.fulfill({ json: { robots: [] } }));
  await page.route("**/api/spec/draft", (r) => {
    api.sent.push({ body: r.request().postDataJSON(), key: r.request().headers()["x-api-key"] });
    return r.fulfill(api.reply);
  });
  await page.goto(`/web/index.html?data=${encodeURIComponent("/web/fixtures/workbench.json")}#/tasks/new`);
  await page.getByLabel("Goal").fill("reach out");
  return api;
}
const key = (page) => page.getByLabel("API key");
const drafter = (page) => page.getByLabel("Drafted by");
const draft = (page) => page.getByRole("button", { name: "Draft task", exact: true });
const done = (page) => expect(page.locator("#task-preview h2")).toBeFocused();

for (const viewport of [{ width: 1440, height: 900 }, { width: 390, height: 844 }]) {
  test.describe(`${viewport.width}px`, () => {
    test.use({ viewport });

    test("keyboard only: a drafter with a server key needs no key, and none is sent", async ({ page }) => {
      const api = await open(page, { anthropic: true, openai: false });
      await expect(page.locator("#app")).not.toContainText(HINT); // keywords use no key
      await drafter(page).focus();
      await page.keyboard.press("a");
      await expect(drafter(page)).toHaveValue("anthropic");
      await page.keyboard.press("Tab");
      await expect(key(page)).toBeFocused();
      await expect(key(page)).toHaveAccessibleDescription(/^Optional: without a key here, the draft uses the server's key\./);
      await expect(key(page)).not.toHaveAttribute("required");
      expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
      await page.keyboard.press("Enter");
      await done(page);
      expect(api.sent).toEqual([{ body: { goal: "reach out", drafter: "anthropic" }, key: undefined }]);
    });
  });
}

test("a typed key is sent and wins; a drafter without a server key still needs one", async ({ page }) => {
  const api = await open(page, { anthropic: true, openai: false });
  await drafter(page).selectOption("anthropic");
  await key(page).fill(KEY);
  await draft(page).click();
  await done(page);
  expect(api.sent.map((s) => s.key)).toEqual([KEY]);
  await drafter(page).selectOption("openai");
  await expect(page.locator("#app")).not.toContainText(HINT);
  await expect(key(page)).toHaveAttribute("required");
  await draft(page).click();
  await expect(page.getByRole("alert")).toContainText("Enter an API key");
  expect(api.sent.length).toBe(1);
});

for (const [name, env] of [["no env_keys (an older server)", undefined], ["env_keys all false (no flag)", { anthropic: false, openai: false }], ["a value that is not true", { anthropic: "yes" }]]) {
  test(`${name}: the key stays required`, async ({ page }) => {
    const api = await open(page, env);
    await drafter(page).selectOption("anthropic");
    await expect(page.locator("#app")).not.toContainText(HINT);
    await expect(key(page)).toHaveAccessibleDescription("Kept in this tab only and sent in a request header with each draft. Never saved.");
    await draft(page).click();
    await expect(page.getByRole("alert")).toContainText("Enter an API key");
    expect(api.sent).toEqual([]);
  });
}

test("a server restarted without the flag: the form asks for the key and sends nothing without one", async ({ page }) => {
  const api = await open(page, { anthropic: true, openai: false });
  await drafter(page).selectOption("anthropic");
  api.session = { ...api.session, csrf: "tok-2", env_keys: { anthropic: false, openai: false } };
  await draft(page).click();
  await expect(page.getByRole("alert")).toContainText("The server was restarted and has no key for anthropic now. Enter your API key, then try again.");
  await expect(page.locator("#app")).not.toContainText(HINT);
  await expect(key(page)).toHaveAttribute("required");
  expect(api.sent).toEqual([]);
  await key(page).fill(KEY);
  await draft(page).click();
  await done(page);
  expect(api.sent.map((s) => s.key)).toEqual([KEY]);
});

test("a refused draft shows the server's reason as text", async ({ page }) => {
  const api = await open(page, { anthropic: true });
  api.reply = { status: 502, json: { error: "HTTP 401: <b>bad</b> key [REDACTED]" } };
  await drafter(page).selectOption("anthropic");
  await draft(page).click();
  await expect(page.getByRole("alert")).toContainText("HTTP 401: <b>bad</b> key [REDACTED]");
  await expect(page.getByRole("alert").locator("b")).toHaveCount(0);
});
