// @vitest-environment node
import { spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { expect, test } from "vitest";

test("the committed client matches only the unchanged contract", () => {
  const dir = mkdtempSync(join(tmpdir(), "contract-"));
  try {
    const copy = join(dir, "schema.json");
    const schema = JSON.parse(readFileSync("../schema/openapi.json", "utf8"));
    const check = () => {
      writeFileSync(copy, JSON.stringify(schema));
      return spawnSync(process.execPath, ["scripts/check-api-drift.mjs", copy], { encoding: "utf8" });
    };
    expect(check().status).toBe(0);
    schema.components.schemas.Picture.properties.asset_id.type = "integer";
    const changed = check();
    expect(changed.status).toBe(1);
    expect(changed.stderr.trim()).toMatch(/^.*src\/api\/schema\.d\.ts.*$/);
  } finally {
    rmSync(dir, { recursive: true });
  }
  // It starts the generator twice, about 1 second on a quiet machine and over 5 on a busy one.
}, 30_000);
