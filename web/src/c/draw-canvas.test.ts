import { Blob as NativeBlob } from "node:buffer";
import { expect, test, vi } from "vitest";
import { preparePng } from "../api/png";
import { colors } from "../base/tokens.gen";
import { drawCanvas } from "./draw-canvas";
import { media } from "./test-support";

function setup(reduce = false) {
  media(reduce);
  const ctx = {
    fillRect: vi.fn(), beginPath: vi.fn(), moveTo: vi.fn(), lineTo: vi.fn(),
    closePath: vi.fn(), fill: vi.fn(), fillStyle: "", getImageData: vi.fn(), putImageData: vi.fn(),
  };
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(ctx as unknown as CanvasRenderingContext2D);
  const root = document.createElement("div");
  const handle = drawCanvas(root);
  return { ctx, root, ...handle };
}

test.each([false, true])("fill tapered pointer paths and keyboard strokes, reduced %s", reduce => {
  const { root, ctx, canvas, clear, hint, destroy } = setup(reduce);
  canvas.setPointerCapture = vi.fn();
  canvas.getBoundingClientRect = () => new DOMRect(0, 0, 256, 256);
  for (const [i, type] of ["pointerdown", "pointermove", "pointerup"].entries()) {
    canvas.dispatchEvent(new PointerEvent(type, { pointerId: 7, clientX: 50 + 20 * i, clientY: 30 }));
  }
  expect(ctx.lineTo.mock.calls.length).toBeGreaterThan(5);
  expect(ctx.closePath).toHaveBeenCalled();
  expect(ctx.fillStyle).toBe(colors.inkChimney);
  ctx.fill.mockClear();
  expect(canvas.tabIndex).toBe(0);
  const key = (shiftKey: boolean) => canvas.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowUp", shiftKey }));
  key(false);
  expect(ctx.fill).not.toHaveBeenCalled();
  key(true);
  expect(ctx.fill).toHaveBeenCalledOnce();
  expect(hint.getAttribute("aria-live")).toBe("polite");
  expect(hint.textContent).toContain("256, 240");
  clear.click();
  expect(ctx.fillRect).toHaveBeenCalledTimes(2);
  destroy();
  key(true);
  clear.click();
  expect(ctx.fill).toHaveBeenCalledOnce();
  expect(ctx.fillRect).toHaveBeenCalledTimes(2);
  expect(root.childElementCount).toBe(0);
});

test("export passes the upload check and strips browser metadata", async () => {
  vi.stubGlobal("Blob", NativeBlob);
  const { canvas, exportPng, destroy } = setup();
  const bytes = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAABGdBTUEAALGPC/xhBQAAAAxJREFUeJxjYGBgAAAABAAB9hc4VQAAAABJRU5ErkJggg==", "base64");
  canvas.toBlob = (done, type) => done(new Blob([bytes], { type }));
  const png = await exportPng();
  expect(png.type).toBe("image/png");
  expect(png.size).toBeLessThan(bytes.length);
  expect(await (await preparePng(png)).arrayBuffer()).toEqual(await png.arrayBuffer());
  destroy();
});
