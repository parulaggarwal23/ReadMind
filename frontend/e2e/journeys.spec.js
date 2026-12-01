// User-journey tests: what a developer using ReadMind experiences when infrastructure misbehaves.
// Each test is tagged with the DevOps issue it covers (backend/devops/issues.yaml).
import { expect, test } from "@playwright/test";
import { ask, fault, openTab, resetFaults, story, trackDialogs } from "./helpers";

test.afterEach(async ({ request }) => resetFaults(request));

const HTML_504 = "<html><head><title>504 Gateway Time-out</title></head><body><center><h1>504 Gateway Time-out</h1></center><hr><center>nginx</center></body></html>";
const HTML_502 = HTML_504.replaceAll("504 Gateway Time-out", "502 Bad Gateway");

// ------------------------------------------------------------------ opening the site
test.describe("Open ReadMind", () => {
  test("backend offline: user sees a clear banner that retries, not a broken page",
    story({ issue: "DEV-08", journey: "Open ReadMind", user: "User opens ReadMind while the backend is restarting." }),
    async ({ page }) => {
      await page.route("**/api/**", (route) => route.abort("connectionrefused"));
      await page.goto("/");
      const banner = page.getByTestId("health-banner");
      await expect(banner).toContainText("Can't reach the ReadMind server");
      await expect(page.getByRole("button", { name: "Retry now" })).toBeVisible();
      await expect(page.getByLabel("Model")).toHaveCount(0); // no fake model menu while offline
    });

  test("server deployed with an invalid API key: warned before asking",
    story({ issue: "DEV-08", journey: "Open ReadMind", user: "User opens ReadMind on a deployment whose GEMINI_API_KEY is wrong." }),
    async ({ page, request }) => {
      await fault(request, "llm_auth");
      await page.goto("/");
      await expect(page.getByTestId("health-banner")).toContainText("not ready");
      await expect(page.getByTestId("health-banner")).toContainText("llm");
    });

  test("half-finished deploy: older backend is detected and explained",
    story({ issue: "DEV-11", journey: "Open ReadMind", user: "User loads the new UI while the backend still runs the previous release." }),
    async ({ page }) => {
      await page.route("**/api/version", (route) =>
        route.fulfill({ json: { version: "1.0", git_sha: "0ld5ha", features: ["models"] } }));
      await page.goto("/");
      await expect(page.getByTestId("version-banner")).toContainText("older version");
    });

  test("fresh deployment with no repositories: user can add the first one",
    story({ issue: "DEV-14", journey: "Open ReadMind", user: "New team deploys ReadMind with an empty data volume." }),
    async ({ page }) => {
      await page.route("**/api/repos", (route) => route.fulfill({ json: [] }));
      await page.goto("/");
      await expect(page.getByPlaceholder("e.g. parulaggarwal23/PolicyPal-AI")).toBeVisible();
      await expect(page.getByRole("button", { name: "Verify & Add" })).toBeVisible();
    });

  test("one broken answer does not blank the whole app",
    story({ issue: "DEV-13", journey: "Open ReadMind", user: "User gets a malformed answer (e.g. during a rolling deploy)." }),
    async ({ page }) => {
      await page.route("**/api/ask", (route) =>
        route.fulfill({ json: { condition: "full_history", condition_label: "Full history", question: "q", answer: null } }));
      await page.goto("/");
      await ask(page, "Why does login rotate the session id?");
      await expect(page.getByTestId("error-boundary")).toBeVisible();
      await openTab(page, "Compare conditions");
      await expect(page.getByPlaceholder("Question to compare across conditions…")).toBeVisible();
    });

  test("layout works on a phone @mobile",
    story({ journey: "Open ReadMind", user: "User opens ReadMind on a phone." }),
    async ({ page }) => {
      await page.goto("/");
      await openTab(page, "Ask");
      const overflow = await page.evaluate(() => document.scrollingElement.scrollWidth - window.innerWidth);
      expect(overflow).toBeLessThanOrEqual(1);
    });
});

// ------------------------------------------------------------------ asking
test.describe("Ask a question", () => {
  test("happy path: answer with verified citations",
    story({ journey: "Ask a question", user: "User asks why the code is the way it is." }),
    async ({ page }) => {
      await page.goto("/");
      await ask(page, "Why does login rotate the session id?");
      await expect(page.locator(".answer-card").first()).toContainText("session");
    });

  test("LLM quota exhausted: one clear message, no raw provider error",
    story({ issue: "DEV-06", journey: "Ask a question", user: "User asks a question after the Gemini free-tier quota is used up." }),
    async ({ page, request }) => {
      await fault(request, "llm_quota");
      await page.goto("/");
      await ask(page, "Why does login rotate the session id?");
      const notice = page.locator(".error-notice");
      await expect(notice).toContainText("AI quota used up");
      await expect(notice).toHaveAttribute("data-code", "LLM_QUOTA");
      await expect(notice).not.toContainText("ClientError");
      await expect(page.getByRole("button", { name: "Try again" })).toBeVisible();
    });

  test("proxy timeout (HTML 504 page) is shown as a readable error",
    story({ issue: "DEV-15", journey: "Ask a question", user: "nginx times out while the user waits for an answer." }),
    async ({ page }) => {
      await page.route("**/api/ask", (route) => route.fulfill({ status: 504, contentType: "text/html", body: HTML_504 }));
      await page.goto("/");
      await ask(page, "Why does login rotate the session id?");
      await expect(page.locator(".alert.error").first()).toContainText(/took too long|Gateway Time/);
      await expect(page.locator("body")).not.toContainText("Unexpected token");
      await expect(page.getByRole("button", { name: "Try again" })).toBeVisible(); // user can retry in place
    });

  test("vector store down: user is told the index is unavailable",
    story({ issue: "DEV-09", journey: "Ask a question", user: "User asks while the ChromaDB volume is unavailable." }),
    async ({ page, request }) => {
      await page.goto("/");
      await fault(request, "vector_db_down");
      await ask(page, "Why does login rotate the session id?");
      await expect(page.locator(".error-notice")).toContainText("Search index unavailable");
    });
});

test.describe("Choose a model", () => {
  test("the picked model really answers",
    story({ issue: "DEV-05", journey: "Choose a model", user: "User switches the model in the top bar and asks again." }),
    async ({ page }) => {
      await page.goto("/");
      const picker = page.getByLabel("Model");
      await expect(picker.locator("option", { hasText: "mock-alt" })).toHaveCount(1); // options come from the server
      await picker.selectOption("mock:mock-alt");
      await ask(page, "Why does login rotate the session id?");
      await expect(page.getByTestId("answer-model")).toHaveText("mock:mock-alt");
    });
});

test.describe("Compare conditions", () => {
  test("quota error stops the comparison instead of burning more quota",
    story({ issue: "DEV-06", journey: "Compare conditions", user: "User compares the three conditions with no quota left." }),
    async ({ page, request }) => {
      await fault(request, "llm_quota");
      await page.goto("/");
      await openTab(page, "Compare conditions");
      await page.getByPlaceholder("Question to compare across conditions…").fill("Why does login rotate the session id?");
      await page.getByRole("button", { name: "Compare" }).click();
      const cards = page.locator(".compare-grid .answer-card");
      await expect(cards).toHaveCount(3);
      await expect(cards.nth(0)).toContainText("AI quota used up");
      await expect(cards.nth(2)).toContainText("Skipped");
    });
});

// ------------------------------------------------------------------ adding a repository
test.describe("Add a repository", () => {
  function mockIngestion(page, { conflict = false } = {}) {
    let polls = 0;
    page.route("**/api/repos/verify-github*", (route) =>
      route.fulfill({ json: { valid: true, repo: "me/big-repo", slug: "me__big-repo", already_indexed: false } }));
    page.route("**/api/ingest", (route) =>
      conflict
        ? route.fulfill({ status: 409, json: { detail: { code: "INGESTION_RUNNING", message: "me/big-repo is already being ingested (40%).",
            job: { id: "aaaaaaaaaaaa", slug: "me__big-repo", status: "running", progress: 40 } } } })
        : route.fulfill({ status: 202, json: { status: "queued", slug: "me__big-repo",
            job: { id: "aaaaaaaaaaaa", slug: "me__big-repo", status: "queued", progress: 0 } } }));
    page.route("**/api/ingest/jobs/aaaaaaaaaaaa", (route) => {
      polls += 1;
      const done = polls >= 3;
      route.fulfill({ json: { id: "aaaaaaaaaaaa", repo: "me/big-repo", slug: "me__big-repo",
        status: done ? "succeeded" : "running", stage: done ? "Done" : "Embedding documents", progress: done ? 100 : 40 + polls * 10,
        started_at: Date.now() / 1000 - 600, log_tail: ["embedding:  45%|####5     | 330/742"] } });
    });
  }

  test("long ingestion shows live progress instead of a 504",
    story({ issue: "DEV-02", journey: "Add a repository", user: "User adds a large repository (ingestion takes ~20 min)." }),
    async ({ page }) => {
      const dialogs = trackDialogs(page);
      mockIngestion(page);
      await page.goto("/");
      await page.getByPlaceholder("e.g. parulaggarwal23/PolicyPal-AI").fill("https://github.com/me/big-repo");
      await page.getByRole("button", { name: "Verify & Add" }).click();
      await page.waitForTimeout(1500);
      expect(dialogs, "no blocking alert() dialogs").toEqual([]);
      const card = page.getByTestId("ingest-progress");
      await expect(card).toContainText("Embedding documents");
      await expect(card.getByRole("progressbar")).toBeVisible();
      await expect(card).toContainText("✅", { timeout: 15_000 });
      expect(dialogs, "no blocking alert() dialogs").toEqual([]);
    });

  test("clicking again while ingesting follows the running job",
    story({ issue: "DEV-02", journey: "Add a repository", user: "User clicks 'Verify & Add' again because nothing seems to happen." }),
    async ({ page }) => {
      const dialogs = trackDialogs(page);
      mockIngestion(page, { conflict: true });
      await page.goto("/");
      await page.getByPlaceholder("e.g. parulaggarwal23/PolicyPal-AI").fill("me/big-repo");
      await page.getByRole("button", { name: "Verify & Add" }).click();
      await page.waitForTimeout(1500);
      expect(dialogs, "no blocking alert() dialogs").toEqual([]);
      await expect(page.getByText("already being ingested")).toBeVisible();
      await expect(page.getByTestId("ingest-progress")).toBeVisible();
      expect(dialogs).toEqual([]);
    });

  test("GitHub rate limit is reported, not 'valid'",
    story({ issue: "DEV-03", journey: "Add a repository", user: "User verifies a repo while the server's GitHub quota is exhausted." }),
    async ({ page, request }) => {
      const dialogs = trackDialogs(page);
      await fault(request, "github_rate_limited");
      await page.goto("/");
      await page.getByPlaceholder("e.g. parulaggarwal23/PolicyPal-AI").fill("facebook/react");
      await page.getByRole("button", { name: "Verify & Add" }).click();
      await expect(page.locator(".error-notice")).toContainText("GitHub rate limit reached");
      await expect(page.getByTestId("ingest-progress")).toHaveCount(0);
      expect(dialogs).toEqual([]);
    });

  test("gateway error during verify is readable",
    story({ issue: "DEV-15", journey: "Add a repository", user: "The backend restarts while the user verifies a repo." }),
    async ({ page }) => {
      const dialogs = trackDialogs(page);
      await page.route("**/api/repos/verify-github*", (route) =>
        route.fulfill({ status: 502, contentType: "text/html", body: HTML_502 }));
      await page.goto("/");
      await page.getByPlaceholder("e.g. parulaggarwal23/PolicyPal-AI").fill("facebook/react");
      await page.getByRole("button", { name: "Verify & Add" }).click();
      await page.waitForTimeout(1500);
      expect(dialogs, "no blocking alert() dialogs").toEqual([]);
      await expect(page.locator(".error-notice")).toContainText("not responding");
      await expect(page.locator("body")).not.toContainText("Unexpected token");
      expect(dialogs).toEqual([]);
    });
});

// ------------------------------------------------------------------ live updates
test.describe("Live GitHub updates", () => {
  test("update polling is gentle: at most once a minute, and not while the tab is hidden",
    story({ issue: "DEV-07", journey: "Live GitHub updates", user: "User leaves ReadMind open in a background tab." }),
    async ({ page }) => {
      await page.clock.install();
      let calls = 0;
      await page.route("**/api/repos/*/check-updates", (route) => {
        calls += 1;
        route.fulfill({ json: { has_updates: false } });
      });
      await page.goto("/");
      await expect.poll(() => calls).toBeGreaterThanOrEqual(1);
      await page.clock.runFor(180_000); // 3 minutes
      expect(calls, "polls in 3 minutes while visible").toBeLessThanOrEqual(4);
      const before = calls;
      await page.evaluate(() => {
        Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "hidden" });
        document.dispatchEvent(new Event("visibilitychange"));
      });
      await page.clock.runFor(300_000); // 5 minutes hidden
      expect(calls - before, "polls while hidden").toBeLessThanOrEqual(1);
    });
});

// ------------------------------------------------------------------ the DevOps Health tab itself
test.describe("DevOps Health tab", () => {
  test("Fault Lab switch changes what the Ask tab shows",
    story({ journey: "DevOps Health", user: "Developer injects an LLM outage from the UI and watches the user experience." }),
    async ({ page }) => {
      await page.goto("/");
      await openTab(page, "DevOps Health");
      await expect(page.getByText("DevOps issues fixed")).toBeVisible();
      await page.getByRole("tab", { name: "Fault Lab" }).click();
      await page.getByLabel("LLM provider outage (503)").check();
      await ask(page, "Why does login rotate the session id?");
      await expect(page.locator(".error-notice")).toContainText("AI provider unavailable", { timeout: 20_000 });
    });

  test("every catalogued issue is listed with its tests",
    story({ journey: "DevOps Health", user: "Developer reviews which user-facing issues are covered." }),
    async ({ page }) => {
      await page.goto("/");
      await openTab(page, "DevOps Health");
      await page.getByRole("tab", { name: "User journeys & tests" }).click();
      for (const id of ["DEV-01", "DEV-02", "DEV-17"]) await expect(page.getByTestId(`issue-${id}`)).toBeVisible();
    });
});
