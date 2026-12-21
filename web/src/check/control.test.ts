import { readFileSync } from "node:fs";
import { expect, test, vi } from "vitest";
import { createCardWall } from "../c/card-wall";
import { event, media } from "../c/test-support";
import { rgbPng } from "./test-png";
import { redraw } from "./wasm";

test("check only the visible replacement and keep its verdict separate from the rebuild", async () => {
  media(true);
  vi.useRealTimers();
  const fetch = vi.fn(async () => new Response(readFileSync("public/card-core.wasm")));
  vi.stubGlobal("fetch", fetch);
  vi.stubGlobal("URL", class extends URL {
    static override createObjectURL() { return "blob:local"; }
    static override revokeObjectURL() {}
  });
  let delivered = new Uint8Array();
  // The wall keeps the downloaded Blob. Only its bytes change between checks here.
  const read = vi.fn(async () => delivered.slice().buffer);
  const png = Object.assign(new Blob([], { type: "image/png" }), { arrayBuffer: read });
  const load = vi.fn(async () => png);
  const recipe = JSON.parse(readFileSync("../services/renderer_py/recipes/foil.json", "utf8"));
  const receipt = vi.fn(async () => ({ clean_recipes: { c9: recipe } }));
  const root = document.createElement("div");
  const wall = createCardWall(root, { load, receipt, onRetry: vi.fn() });
  try {
    wall.apply(event("card.queued", { card: "c2", helper: "helper-1", picture: true, template: "foil-v1" }));
    expect(root.querySelector("button")).toBeNull();
    wall.apply(event("card.rebuilt", { card: "c9", replaces: "c2" }, 2));
    wall.apply(event("receipt.ready", { status: "complete" }, 3));
    const tile = root.querySelector('[data-card="c9"]')!;
    const button = tile.querySelector("button")!;
    expect(button.textContent).toBe("Check this card");
    expect(load).toHaveBeenCalledExactlyOnceWith("c9");
    expect(receipt).not.toHaveBeenCalled();
    expect(fetch).not.toHaveBeenCalled();
    // No canvas is involved: the module decodes these real PNG bytes.
    const canvas = vi.spyOn(HTMLCanvasElement.prototype, "getContext");
    const pixels = await redraw(recipe);
    delivered = rgbPng(pixels);
    const result = tile.querySelector('[role="status"]')!;
    const shapes = new Set<string>();
    for (const expected of ["Pass", "Differs", "Could not check"]) {
      if (expected === "Differs") {
        pixels.data[0] = pixels.data[0]! ^ 1;
        delivered = rgbPng(pixels);
      }
      if (expected === "Could not check") receipt.mockRejectedValueOnce(new Error("offline"));
      button.click();
      expect(result.textContent).toBe("");
      await vi.waitFor(() => expect(result.textContent).toBe(expected));
      expect(result.querySelectorAll("svg path")).toHaveLength(2);
      shapes.add(result.querySelector<HTMLElement>("[data-shape]")!.dataset.shape!);
    }
    expect(shapes.size).toBe(3);
    expect(read).toHaveBeenCalledTimes(2);
    expect(canvas).not.toHaveBeenCalled();
    expect(load).toHaveBeenCalledTimes(1);
    expect(tile.querySelector("[data-verdict=rebuilt]")).toBeTruthy();
    wall.apply(event("card.released", { card: "c9" }, 4));
    expect(tile.querySelector('button, [role="status"]')).toBeNull();
  } finally {
    wall.destroy();
  }
});
