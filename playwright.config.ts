import { defineConfig, devices } from "@playwright/test";

export default defineConfig({
  testDir: "./plugins",
  testMatch: /.*\.spec\.ts/,
  timeout: 60000,
  expect: {
    timeout: 10000,
  },
  fullyParallel: false,
  workers: 1,
  // CI absorbs genuine test flakiness with 2 retries; local runs stay strict.
  // Strict compare on the literal "true" GitHub Actions exports, so CI="false"/CI=1 stay at 0.
  // `trace: "on-first-retry"` and `video: "retain-on-failure"` keep artifacts for retried failures.
  retries: process.env.CI === "true" ? 2 : 0,
  reporter: [["list"], ["html", { open: "never", outputFolder: "playwright-report" }]],
  use: {
    baseURL: process.env.COCKPIT_URL || "https://127.0.0.1:9090",
    ignoreHTTPSErrors: true,
    viewport: { width: 1440, height: 900 },
    trace: "on-first-retry",
    screenshot: "only-on-failure",
    video: "retain-on-failure",
  },
  projects: [
    {
      name: "chromium",
      use: { ...devices["Desktop Chrome"] },
    },
    {
      name: "firefox",
      use: { ...devices["Desktop Firefox"] },
    },
  ],
});
