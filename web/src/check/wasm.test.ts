// @vitest-environment node
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { expect, test, vi } from "vitest";
import { cardFile, rgbPng } from "./test-png";
import { redraw, verifyPng } from "./wasm";

test("the shipped module reproduces native RGB and rejects a picture recipe", async () => {
  const bytes = readFileSync("public/card-core.wasm");
  const vectors: { name: string; recipe: object; sha256: string }[] =
    JSON.parse(readFileSync("../crates/card-core/tests/vectors/cases.json", "utf8"));
  const clean = vectors.filter(v => v.name.startsWith("bundle-"));
  expect(clean.length).toBeGreaterThan(0);
  const load = vi.spyOn(globalThis, "fetch").mockImplementation(async () => new Response(bytes));
  try {
    for (const { recipe, sha256 } of clean) {
      const { data, width, height } = await redraw(recipe);
      expect(data.length).toBe(width * height * 4);
      const rgb = new Uint8Array(width * height * 3);
      for (let i = 0, j = 0; i < data.length; i++) {
        if (i % 4 !== 3) rgb[j++] = data[i]!;
        else if (data[i] !== 255) throw new Error("Unexpected transparency");
      }
      expect(createHash("sha256").update(rgb).digest("hex")).toBe(sha256);
    }
    await expect(redraw(vectors.find(v => v.name === "globe-v1-snowman")!.recipe)).rejects.toThrow();
    expect(load).toHaveBeenCalledTimes(1);
  } finally { load.mockRestore(); }
});

test("only the clean card file itself passes, byte for byte", async () => {
  const bytes = readFileSync("public/card-core.wasm");
  const vectors: { name: string; recipe: object }[] =
    JSON.parse(readFileSync("../crates/card-core/tests/vectors/cases.json", "utf8"));
  const recipe = vectors.find(v => v.name === "bundle-globe-v1")!.recipe;
  const picture = vectors.find(v => v.name === "globe-v1-snowman")!.recipe;
  const load = vi.spyOn(globalThis, "fetch").mockImplementation(async () => new Response(bytes));
  try {
    const png = await cardFile(recipe);
    expect(await verifyPng(recipe, png)).toBe(1);
    // The same pixels saved by another encoder still differ: that file has room for more.
    const pixels = await redraw(recipe);
    expect(await verifyPng(recipe, rgbPng(pixels))).toBe(0);
    const flipped = png.slice();
    flipped[png.length >> 1] = flipped[png.length >> 1]! ^ 1;
    expect(await verifyPng(recipe, flipped)).toBe(0);
    expect(await verifyPng(recipe, png.slice(0, png.length - 20))).toBe(0);
    expect(await verifyPng(recipe, new Uint8Array())).toBe(-1);
    expect(await verifyPng(recipe, new TextEncoder().encode("<html>busy</html>"))).toBe(-1);
    expect(await verifyPng(picture, png)).toBe(-1);
  } finally { load.mockRestore(); }
});
