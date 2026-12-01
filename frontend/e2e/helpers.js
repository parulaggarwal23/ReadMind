import { expect } from "@playwright/test";

/** Playwright test options carrying the DevOps issue id, the user journey and what the user does. */
export function story({ issue, journey, user }) {
  const annotation = [{ type: "journey", description: journey }];
  if (issue) annotation.push({ type: "issue", description: issue });
  if (user) annotation.push({ type: "user", description: user });
  return { annotation };
}

/** Turn a server-side fault on/off (Fault Lab). Always reset in afterEach. */
export async function fault(request, name, enabled = true, value = undefined) {
  const r = await request.post("/api/devops/faults", { data: { name, enabled, value } });
  expect(r.ok(), `fault endpoint for ${name}`).toBeTruthy();
}

export async function resetFaults(request) {
  await request.post("/api/devops/faults/reset").catch(() => {});
}

/** Collect browser dialogs (alert/confirm): a good UI shows inline messages instead. */
export function trackDialogs(page) {
  const dialogs = [];
  page.on("dialog", async (d) => {
    dialogs.push(d.message());
    await d.dismiss().catch(() => {});
  });
  return dialogs;
}

export async function openTab(page, name) {
  // tab labels may carry an emoji prefix ("🧪 DevOps Health"); "Ask" must not match other tabs
  const escaped = name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  await page.getByRole("tab", { name: new RegExp(`(^|\\s)${escaped}$`) }).click();
}

export async function ask(page, question) {
  await openTab(page, "Ask");
  await page.getByPlaceholder(/Ask why the code/).fill(question);
  await page.getByRole("button", { name: /^Ask$/ }).click();
}
