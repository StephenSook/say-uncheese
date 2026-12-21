import { defineConfig } from "@playwright/test";

export default defineConfig({
  testMatch: "capture.spec.ts",
  outputDir: "../../test-results/stills-capture",
  timeout: 300_000,
  use: { browserName: "chromium", reducedMotion: "reduce" },
});
