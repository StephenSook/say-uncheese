import { execFileSync } from "node:child_process";
import { randomUUID } from "node:crypto";
import type { Plugin, UserConfig } from "vite";

const api = "http://127.0.0.1:8787";

function frontStamp(): Plugin {
  let stamp: { sha: string; build: string };
  return {
    name: "front-stamp",
    apply: "build",
    buildStart() {
      const sha = process.env.SAY_UNCHEESE_BUILD_SHA ||
        execFileSync("git", ["rev-parse", "HEAD"], { encoding: "utf8" }).trim();
      const run = process.env.GITHUB_RUN_ID;
      const attempt = process.env.GITHUB_RUN_ATTEMPT || "1";
      if (!/^[0-9a-f]{40}$/.test(sha) || (run && !/^\d+$/.test(run)) || !/^\d+$/.test(attempt)) {
        throw new Error("Expected a full commit SHA and numeric workflow run and attempt.");
      }
      stamp = { sha, build: [sha, run || randomUUID(), attempt].join("-") };
      this.emitFile({ type: "asset", fileName: "front.json", source: JSON.stringify(stamp) });
    },
    transformIndexHtml() {
      return [{ tag: "meta", attrs: { name: "say-uncheese-build", content: stamp.build } }];
    },
  };
}

export default {
  plugins: [frontStamp()],
  server: {
    host: "127.0.0.1",
    proxy: { "/v1": api, "/health": api, "/status.json": api, "/numbers.json": api },
  },
} as UserConfig;
