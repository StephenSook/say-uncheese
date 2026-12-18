import { expect, test, vi } from "vitest";
import { drawing } from "./draw";

test("scale pointer strokes to the backing store, clear and export a PNG", async () => {
  const ctx = { fillRect: vi.fn(), beginPath: vi.fn(), moveTo: vi.fn(), lineTo: vi.fn(), stroke: vi.fn() };
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(ctx as unknown as CanvasRenderingContext2D);
  const { canvas, clear, exportPng } = drawing();
  expect([canvas.width, canvas.height]).toEqual([512, 512]);
  canvas.setPointerCapture = vi.fn();
  canvas.getBoundingClientRect = () => new DOMRect(10, 20, 256, 256);
  for (const type of ["pointerdown", "pointermove", "pointerup", "pointermove"]) {
    canvas.dispatchEvent(new PointerEvent(type, { pointerId: 5, clientX: 110, clientY: 80 }));
  }
  expect(ctx.lineTo).toHaveBeenCalledWith(200, 120);
  expect(ctx.stroke).toHaveBeenCalledTimes(2);
  expect(canvas.tabIndex).toBe(0);
  canvas.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowLeft" }));
  canvas.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowDown", shiftKey: true }));
  expect(ctx.stroke).toHaveBeenCalledTimes(3);
  clear.click();
  expect(ctx.fillRect).toHaveBeenCalledTimes(2);
  canvas.toBlob = (cb, type) => cb(new Blob([], { type }));
  expect((await exportPng()).type).toBe("image/png");
  vi.restoreAllMocks();
});
