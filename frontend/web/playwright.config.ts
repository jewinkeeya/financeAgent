import { defineConfig, devices } from "@playwright/test";
import { fileURLToPath } from "node:url";
import path from "node:path";

const webRoot = path.dirname(fileURLToPath(import.meta.url));
const frontendRoot = path.resolve(webRoot, "..");
const repoRoot = path.resolve(frontendRoot, "..");
const backendRoot = path.join(repoRoot, "backend");

const runId = process.env.KEEYA_E2E_RUN_ID?.trim() || "local";
const apiPort = process.env.KEEYA_E2E_API_PORT?.trim() || "18080";
const verifierPort = process.env.KEEYA_E2E_VERIFIER_PORT?.trim() || "18081";
const webPort = process.env.KEEYA_E2E_WEB_PORT?.trim() || "4173";
const previewPort = process.env.KEEYA_E2E_PREVIEW_PORT?.trim() || "4174";
const runtimeDir = path.join(webRoot, ".playwright-runtime", "20260426-05", runId);
const databasePath = process.env.KEEYA_E2E_DATABASE_PATH?.trim()
  || path.join(runtimeDir, "e2e.sqlite");
const apiBaseURL = process.env.VITE_KEEYA_API_BASE_URL?.trim()
  || `http://127.0.0.1:${apiPort}`;
const webBaseURL = process.env.PLAYWRIGHT_BASE_URL?.trim()
  || `http://127.0.0.1:${webPort}`;

const backendPythonPath = [
  ".",
  "api/src",
  "worker/src",
  "teams-bot/src",
  "domain/src",
  "skills/src",
  "contracts/src",
  process.env.PYTHONPATH,
].filter(Boolean).join(path.delimiter);

const sharedBackendEnv = {
  ...process.env,
  ALL_PROXY: "",
  AUTH_ENABLED: "true",
  HTTP_PROXY: "",
  HTTPS_PROXY: "",
  KEEYA_DATABASE_URL: `sqlite:///${databasePath}`,
  KEEYA_E2E_DATABASE_PATH: databasePath,
  KEEYA_E2E_RUNTIME_DIR: runtimeDir,
  KEEYA_E2E_RUN_ID: runId,
  KEEYA_ENV_FILE: "/dev/null",
  KEEYA_INVOICE_OCR_PROVIDER: "fake_success",
  KEEYA_VERIFIER_API_KEY: "playwright-e2e-verifier-key",
  KEEYA_VERIFIER_BASE_URL: `http://127.0.0.1:${verifierPort}`,
  KEEYA_VERIFIER_ENABLED: "true",
  KEEYA_VERIFIER_MODEL: "playwright-e2e-verifier",
  KEEYA_VERIFIER_MODEL_FAMILY: "independent-verifier",
  KEEYA_VERIFIER_PROVIDER: "anthropic_messages",
  NO_PROXY: "127.0.0.1,localhost",
  PYTHONPATH: backendPythonPath,
  USE_FAKE_OCR_PROVIDER: "1",
  VERIFIER_PROVIDER_MODE: "live",
  all_proxy: "",
  http_proxy: "",
  https_proxy: "",
  no_proxy: "127.0.0.1,localhost",
};

export default defineConfig({
  expect: {
    timeout: 10_000,
  },
  forbidOnly: Boolean(process.env.CI),
  fullyParallel: false,
  globalTimeout: 5 * 60 * 1000,
  outputDir: "test-results",
  projects: [
    {
      name: "chromium",
      use: { ...devices["Desktop Chrome"] },
    },
    {
      name: "firefox",
      use: { ...devices["Desktop Firefox"] },
    },
    {
      name: "webkit",
      use: { ...devices["Desktop Safari"] },
    },
  ],
  reporter: [
    ["list"],
    ["html", { open: "never", outputFolder: "playwright-report" }],
  ],
  retries: process.env.CI ? 2 : 0,
  testDir: "tests/e2e",
  timeout: 60_000,
  use: {
    baseURL: webBaseURL,
    screenshot: "only-on-failure",
    trace: "on-first-retry",
    video: "retain-on-failure",
  },
  webServer: [
    {
      command: `node tests/e2e/verifier-mock.mjs ${verifierPort}`,
      cwd: webRoot,
      reuseExistingServer: !process.env.CI,
      stderr: "pipe",
      stdout: "pipe",
      timeout: 30_000,
      url: `http://127.0.0.1:${verifierPort}/health`,
    },
    {
      command: [
        "uv run python ../frontend/web/tests/e2e/setup-runtime.py prepare",
        `uv run python -m keeya_api.main --host 127.0.0.1 --port ${apiPort} --env-file /dev/null --log-level info`,
      ].join(" && "),
      cwd: backendRoot,
      env: sharedBackendEnv,
      reuseExistingServer: !process.env.CI,
      stderr: "pipe",
      stdout: "pipe",
      timeout: 120_000,
      url: `${apiBaseURL}/health`,
    },
    {
      command: [
        "pnpm build:development",
        "node tests/e2e/preview-proxy.mjs",
      ].join(" && "),
      cwd: webRoot,
      env: {
        ...process.env,
        KEEYA_E2E_PREVIEW_PORT: previewPort,
        KEEYA_E2E_WEB_PORT: webPort,
        VITE_KEEYA_API_BASE_URL: "",
        VITE_KEEYA_API_GATEWAY_PREFIX: "/api",
        VITE_KEEYA_API_PROXY_TARGET: apiBaseURL,
      },
      reuseExistingServer: !process.env.CI,
      stderr: "pipe",
      stdout: "pipe",
      timeout: 120_000,
      url: webBaseURL,
    },
  ],
  workers: 1,
});
