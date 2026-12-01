// End-to-end user-journey tests: a real browser drives the production build against a real backend
// (mock LLM, offline embeddings, seeded demo repository). Results feed the DevOps Health tab.
//
//   npm run test:e2e                      # starts backend + `vite preview` automatically
//   E2E_EXTERNAL=1 E2E_BASE_URL=... npm run test:e2e   # against servers you started yourself
import { defineConfig, devices } from "@playwright/test";
import os from "node:os";
import path from "node:path";

const DEVOPS = path.resolve("../backend/data/devops");
const PY = process.env.E2E_PYTHON || "python";
const API_PORT = process.env.E2E_API_PORT || "8765";
const UI_PORT = process.env.E2E_UI_PORT || "4173";
const DATA = process.env.E2E_DATA_DIR || path.join(os.tmpdir(), "readmind-e2e-data");

export default defineConfig({
  testDir: "./e2e",
  timeout: 45_000,
  expect: { timeout: 10_000 },
  fullyParallel: false, // tests toggle server-side faults; run them one at a time
  workers: 1,
  retries: process.env.CI ? 1 : 0, // a pass on retry is reported as "flaky" in the DevOps tab
  outputDir: path.join(DEVOPS, "e2e-artifacts"),
  reporter: [
    ["list"],
    ["json", { outputFile: process.env.E2E_JSON || path.join(DEVOPS, "e2e_report.json") }],
    ["junit", { outputFile: path.join(DEVOPS, "e2e_junit.xml") }],
    ["html", { outputFolder: path.join(DEVOPS, "e2e-html"), open: "never" }],
  ],
  metadata: { git_sha: process.env.GITHUB_SHA?.slice(0, 10) || process.env.GIT_SHA || "local" },
  use: {
    baseURL: process.env.E2E_BASE_URL || `http://127.0.0.1:${UI_PORT}`,
    screenshot: "only-on-failure",
    trace: "retain-on-failure",
  },
  projects: [
    { name: "desktop", use: { ...devices["Desktop Chrome"] }, grepInvert: /@mobile/ },
    { name: "mobile", use: { ...devices["Pixel 7"] }, grep: /@mobile/ },
  ],
  webServer: process.env.E2E_EXTERNAL
    ? undefined
    : [
        {
          command: `${PY} -m devops.seed_demo_data && ${PY} -m uvicorn api.main:app --host 127.0.0.1 --port ${API_PORT}`,
          cwd: "../backend",
          url: `http://127.0.0.1:${API_PORT}/api/health/live`,
          timeout: 120_000,
          reuseExistingServer: !process.env.CI,
          env: {
            DATA_DIR: DATA,
            LLM_PROVIDER: "mock",
            EMBED_MODEL: "hash",
            USE_RERANKER: "false",
            WARMUP: "false",
            LLM_MODEL_OPTIONS: "mock:mock-alt",
            DEVOPS_FAULTS_ENABLED: "true",
            DEVOPS_ALLOW_RUNS: "false",
            GITHUB_WEBHOOK_SECRET: "e2e-secret",
          },
        },
        {
          command: `npx vite build && npx vite preview --host 127.0.0.1 --port ${UI_PORT} --strictPort`,
          url: `http://127.0.0.1:${UI_PORT}`,
          timeout: 120_000,
          reuseExistingServer: !process.env.CI,
          env: { VITE_BACKEND: `http://127.0.0.1:${API_PORT}` },
        },
      ],
});
