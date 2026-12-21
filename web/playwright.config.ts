import { defineConfig } from "@playwright/test";

const baseURL = "http://127.0.0.1:5179";

export default defineConfig({
  testDir: "./tests",
  testIgnore: "**/stills/**",
  use: { baseURL, browserName: "chromium", reducedMotion: "reduce" },
  webServer: [
    {
      cwd: "..",
      command: ".venv/bin/python -B -m tests.web.scripted_api",
      url: "http://127.0.0.1:8787/health",
    },
    { command: "vite --port 5179 --strictPort", url: baseURL },
  ],
});
