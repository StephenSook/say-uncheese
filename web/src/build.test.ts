// @vitest-environment node
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { build } from "vite";
import { expect, test, vi } from "vitest";

test("the page and front.json identify one build and load external CSS", async () => {
  const outDir = mkdtempSync(join(tmpdir(), "front-"));
  const sha = "a".repeat(40);
  vi.stubEnv("SAY_UNCHEESE_BUILD_SHA", sha);
  vi.stubEnv("GITHUB_RUN_ID", "123");
  try {
    for (const attempt of ["1", "2"]) {
      vi.stubEnv("GITHUB_RUN_ATTEMPT", attempt);
      await build({ build: { outDir, emptyOutDir: true }, logLevel: "silent" });
      const id = sha + "-123-" + attempt;
      const stamp = JSON.parse(readFileSync(join(outDir, "front.json"), "utf8"));
      expect(stamp).toEqual({ sha, build: id });
      const html = readFileSync(join(outDir, "index.html"), "utf8");
      expect(html).toContain(`<meta name="say-uncheese-build" content="${id}">`);
      expect(html).not.toMatch(/<style\b/);
      expect(html).toMatch(/href="\/assets\/[^"]+\.css"/);
    }
  } finally {
    vi.unstubAllEnvs();
    rmSync(outDir, { recursive: true });
  }
});
