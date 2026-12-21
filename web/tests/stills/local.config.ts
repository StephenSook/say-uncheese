import { defineConfig } from "@playwright/test";
import { fileURLToPath } from "node:url";

// Preview has the production build mark. It inherits the dev server's API proxy.
const baseURL = "http://127.0.0.1:5179";

export default defineConfig({
  testMatch: "local.spec.ts",
  timeout: 120_000,
  outputDir: "../../test-results/stills-local",
  use: { baseURL },
  webServer: [
    {
      cwd: fileURLToPath(new URL("../../../", import.meta.url)),
      command: ".venv/bin/python -B -m tests.web.scripted_api",
      url: "http://127.0.0.1:8787/health",
    },
    {
      cwd: fileURLToPath(new URL("../../", import.meta.url)),
      command: "vite build && vite preview --host 127.0.0.1 --port 5179 --strictPort",
      url: baseURL,
    },
  ],
});
