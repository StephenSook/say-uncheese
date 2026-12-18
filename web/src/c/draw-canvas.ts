import { getStroke } from "perfect-freehand";
import { canvasPng, preparePng } from "../api/png";
import { colors } from "../base/tokens.gen";
import "./draw-canvas.css";

let serial = 0;
export function drawCanvas(root: HTMLElement) {
  const canvas = document.createElement("canvas");
  canvas.className = "draw-canvas";
  canvas.width = canvas.height = 512;
  canvas.tabIndex = 0;
  canvas.setAttribute("aria-label", "Draw your face");
  const clear = document.createElement("button");
  clear.type = "button";
  clear.textContent = "Clear";
  const hint = document.createElement("p");
  hint.id = "draw-position-" + ++serial;
  hint.setAttribute("aria-live", "polite");
  canvas.setAttribute("aria-describedby", hint.id);
  const ctx = canvas.getContext("2d")!;
  const clamp = (n: number) => Math.max(0, Math.min(512, n));
  let active: number | undefined;
  let x = 256, y = 256;
  let points: number[][] = [];
  let saved: ImageData;
  const events = new AbortController();
  const { signal } = events;

  function reset() {
    active = undefined;
    x = y = 256;
    hint.textContent = "Use the arrow keys to move. Hold Shift to draw.";
    ctx.fillStyle = colors.cardSnow;
    ctx.fillRect(0, 0, canvas.width, canvas.height);
  }

  // Paint only the current stroke again so its trailing taper follows the pen.
  function ink(stroke: number[][]) {
    const taper = stroke.length > 2 ? 12 : 0;
    const outline = getStroke(stroke, {
      size: 7, thinning: .35, last: true, start: { taper }, end: { taper },
    });
    ctx.fillStyle = colors.inkChimney;
    ctx.beginPath();
    outline.forEach(([px, py], i) => {
      if (i) ctx.lineTo(px!, py!);
      else ctx.moveTo(px!, py!);
    });
    ctx.closePath();
    ctx.fill();
  }
  function stroke(e: PointerEvent) {
    if (active !== e.pointerId) return;
    const box = canvas.getBoundingClientRect();
    points.push([clamp((e.clientX - box.left) * canvas.width / box.width),
      clamp((e.clientY - box.top) * canvas.height / box.height)]);
    ctx.putImageData(saved, 0, 0);
    ink(points);
  }
  canvas.addEventListener("pointerdown", e => {
    if (active !== undefined || e.button !== 0) return;
    active = e.pointerId;
    canvas.setPointerCapture(active);
    saved = ctx.getImageData(0, 0, canvas.width, canvas.height);
    points = [];
    stroke(e);
  }, { signal });
  canvas.addEventListener("pointermove", stroke, { signal });
  for (const type of ["pointerup", "pointercancel", "lostpointercapture"] as const) {
    canvas.addEventListener(type, e => {
      if (active !== e.pointerId) return;
      if (type === "pointerup") stroke(e);
      active = undefined;
    }, { signal });
  }
  canvas.addEventListener("keydown", e => {
    if (active !== undefined) return;
    const from = [x, y];
    switch (e.key) {
      case "ArrowUp": y = clamp(y - 8); break;
      case "ArrowDown": y = clamp(y + 8); break;
      case "ArrowLeft": x = clamp(x - 8); break;
      case "ArrowRight": x = clamp(x + 8); break;
      default: return;
    }
    e.preventDefault();
    if (e.shiftKey) ink([from, [x, y]]);
    hint.textContent = "Position " + x + ", " + y + ". Hold Shift and use the arrow keys to draw.";
  }, { signal });
  clear.addEventListener("click", reset, { signal });
  reset();
  root.append(canvas, clear, hint);
  return {
    canvas, clear, hint,
    exportPng: async () => preparePng(await canvasPng(canvas)),
    destroy() {
      events.abort();
      canvas.remove();
      clear.remove();
      hint.remove();
    },
  };
}
