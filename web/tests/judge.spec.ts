import { execFileSync } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test } from "@playwright/test";
import { build } from "vite";

const site = "https://workshop.test";
const repo = "https://github.com/StephenSook/say-uncheese";
const types: Record<string, string> = {
  html: "text/html", css: "text/css", js: "text/javascript", woff2: "font/woff2",
};

async function bundle(sample: boolean, output: string) {
  const folder = sample ? output : "../evidence/core-scene";
  if (sample) {
    const sha = execFileSync("git", ["rev-parse", "HEAD"], { encoding: "utf8" }).trim();
    execFileSync(".venv/bin/python", ["-B", "-c",
      "import sys; from pathlib import Path; from tests.meta.test_gen_judge import sample; " +
      "sample(Path(sys.argv[1]), sys.argv[2])", folder, sha], { cwd: ".." });
  }
  const result = await build({
    configLoader: "runner", logLevel: "error", build: { write: false },
    plugins: sample ? [{
      name: "test-folder", enforce: "pre",
      load(id) {
        if (id.endsWith("/judge/run.gen.ts")) return readFileSync(join(folder, "run.ts"), "utf8");
      },
    }] : [],
  });
  if (!("output" in result)) throw new Error("Expected a single web build");
  const entry = result.output.find(f => f.type === "chunk" && f.isEntry);
  if (entry?.type !== "chunk") throw new Error("Missing web entry");
  const assets = new Map(result.output.map(file => ["/" + file.fileName, file]));
  return { assets, folder, entry };
}

for (const hash of ["blocked", "nothing"]) {
  test("open /judge#" + hash, async ({ page }) => {
    const errors: Error[] = [];
    page.on("pageerror", error => errors.push(error));
    await page.goto("/judge#" + hash);
    const blocked = page.locator("section#blocked h2");
    await expect(blocked).toHaveText("It stays blocked");
    if (hash === "blocked") {
      await expect(blocked).toBeInViewport();
      await expect(page.locator("section#blocked")).toBeInViewport();
    } else {
      await expect(page.getByRole("heading", { name: "The proof" })).toBeInViewport();
      expect(await page.evaluate(() => scrollY)).toBe(0);
    }
    expect(errors).toEqual([]);
  });
}

test("the saved run loads separately and stays within the main bundle budget", async ({}, info) => {
  const { entry, assets } = await bundle(true, info.outputPath("."));
  // Include the shared modules loaded on the main page, once each.
  const initial = new Set([entry.fileName]);
  let bytes = 0;
  for (const name of initial) {
    const file = assets.get("/" + name);
    if (file?.type !== "chunk") throw new Error("Missing script " + name);
    bytes += Buffer.byteLength(file.code);
    for (const dependency of file.imports) initial.add(dependency);
  }
  // Production JS bytes measured on the finished design at 7fc6565.
  console.log("Main page JS bytes", bytes, "change", bytes - 117644);
  expect(bytes).toBeLessThanOrEqual(117644 + 2000);
  expect(entry.dynamicImports.some(name => name.includes("judge-"))).toBe(true);
  expect(entry.dynamicImports.some(name => name.includes("evidence-"))).toBe(true);
  expect(assets.has("/index.html")).toBe(true);
});

// Serve the actual production chunks from memory, without a workshop or a listening port.
for (const width of [390, 1440]) {
  for (const sample of [false, true]) {
    test(`judge at ${width}, ${sample ? "test folder" : "published data"}`, async ({ page }, info) => {
      const { folder, assets } = await bundle(sample, info.outputPath("."));
      const unexpected: string[] = [];
      await page.route("**/*", route => {
        const url = new URL(route.request().url());
        const path = /^\/judge\/?$/.test(url.pathname) ? "/index.html" : url.pathname;
        const file = assets.get(path);
        if (url.origin !== site || !file) {
          unexpected.push(url.origin + url.pathname);
          return route.abort();
        }
        return route.fulfill({
          body: Buffer.from(file.type === "chunk" ? file.code : file.source),
          contentType: types[path.split(".").pop()!],
        });
      });
      await page.setViewportSize({ width, height: 844 });
      await page.emulateMedia({ reducedMotion: "reduce" });
      await page.goto(site + (width === 390 ? "/judge" : "/judge/?plain=1"));
      await expect(page.getByRole("heading", { name: "The proof" })).toBeVisible();
      await page.evaluate(() => document.fonts.ready);
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);

      const gate = join(folder, sample ? "gate.json" : "GATE.json");
      const links = page.getByRole("link");
      const expected = [site + "/", site + "/evidence"];
      if (existsSync(gate)) {
        const { run } = JSON.parse(readFileSync(gate, "utf8"));
        const { build } = JSON.parse(readFileSync(join(folder, run, "run.json"), "utf8"));
        expect(build).toMatch(/^[a-f0-9]{40}$/i);
        // The CI checkout has only its tip. In a full clone also resolve the tested commit.
        const shallow = execFileSync("git", ["rev-parse", "--is-shallow-repository"], { encoding: "utf8" });
        if (sample || shallow.trim() === "false") execFileSync("git", ["cat-file", "-e", build + "^{commit}"]);
        expected.push(repo + "/commit/" + build);
        for (const file of ["run.json", "records.json", "controls.json", "receipt.json"]) {
          expect(existsSync(join(folder, run, file))).toBe(true);
          expected.push(repo + "/blob/main/evidence/core-scene/" + run + "/" + file);
        }
        await expect(page.getByRole("meter")).toHaveCount(2);
      } else {
        expect(existsSync("../docs/EVIDENCE.md")).toBe(true);
        expected.push(repo + "/blob/main/docs/EVIDENCE.md");
      }
      const hrefs = await links.evaluateAll(items => items.map(a => (a as HTMLAnchorElement).href));
      expect([...new Set(hrefs)].sort()).toEqual(expected.sort());
      await expect(page.locator("a[target]")).toHaveCount(0);
      for (const control of await page.locator("a,button").all()) {
        await page.keyboard.press("Tab");
        await expect(control).toBeFocused();
        const [w, h, ring] = await control.evaluate(async el => {
          await Promise.all(el.getAnimations().map(a => a.finished));
          const { width, height } = el.getBoundingClientRect();
          return [width, height, getComputedStyle(el).outlineWidth] as const;
        });
        expect(w).toBeGreaterThanOrEqual(44);
        expect(h).toBeGreaterThanOrEqual(44);
        expect(ring).toBe("3px");
      }
      expect(unexpected).toEqual([]);
    });
  }
}
