import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test } from "@playwright/test";

test("capture both widths, opening a single visit only on request", async ({ request, baseURL }, info) => {
  const script = ["-I", "scripts/stills.py"];
  const options = { cwd: "..", encoding: "utf8" } as const;
  const visits = async () => (await (await request.get("/status.json")).json()).workshops_open;
  const before = await visits();
  const { build } = await (await request.get("/front.json")).json();
  for (const visit of [false, true]) {
    const out = info.outputPath(visit ? "visit" : "public");
    execFileSync(".venv/bin/python", [...script, "--origin", baseURL!, "--out", out,
      ...visit ? ["--visit"] : []], options);
    const index = JSON.parse(readFileSync(join(out, "index.json"), "utf8"));
    expect(index.origin).toBe(baseURL);
    expect(index.build).toBe(build);
    expect(index.visit).toBe(visit);
    expect(await visits()).toBe(before + Number(visit));
    const count = visit ? 22 : 10;
    expect(index.screens).toHaveLength(count);
    for (const { file, width } of index.screens) {
      const png = readFileSync(join(out, file));
      expect([png.readUInt32BE(16), png.readUInt32BE(20)]).toEqual(
        width === 390 ? [1170, 2532] : [1440, 900]);
    }
    expect(execFileSync(".venv/bin/python", [...script, "--check", out], options))
      .toContain(count + " stills");
  }
});
