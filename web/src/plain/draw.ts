import { canvasPng } from "../api/png";

export function drawing() {
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = 512;
  canvas.setAttribute("aria-label", "Draw your face");
  canvas.tabIndex = 0;
  const hint = document.createElement("p");
  hint.id = "draw-hint";
  hint.textContent = "Use the arrow keys to move. Hold Shift to draw.";
  canvas.setAttribute("aria-describedby", hint.id);
  canvas.style.touchAction = "none";
  const ctx = canvas.getContext("2d")!;
  ctx.lineWidth = 6;
  ctx.lineCap = ctx.lineJoin = "round";
  let active: number | undefined;
  let x = 256, y = 256;
  canvas.onkeydown = e => {
    if (active !== undefined || !["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight"].includes(e.key)) return;
    e.preventDefault();
    ctx.beginPath();
    ctx.moveTo(x, y);
    const clamp = (n: number) => Math.max(0, Math.min(512, n));
    if (e.key === "ArrowLeft") x = clamp(x - 8);
    if (e.key === "ArrowRight") x = clamp(x + 8);
    if (e.key === "ArrowUp") y = clamp(y - 8);
    if (e.key === "ArrowDown") y = clamp(y + 8);
    if (e.shiftKey) {
      ctx.lineTo(x, y);
      ctx.stroke();
    }
    hint.textContent = "Position " + x + ", " + y + ". Hold Shift and use the arrow keys to draw.";
  };

  const clear = document.createElement("button");
  clear.textContent = "Clear";
  clear.onclick = () => {
    active = undefined;
    x = y = 256;
    hint.textContent = "Use the arrow keys to move. Hold Shift to draw.";
    ctx.fillStyle = "white";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
  };
  clear.click();

  function point(e: PointerEvent) {
    const rect = canvas.getBoundingClientRect();
    return [(e.clientX - rect.left) * canvas.width / rect.width,
      (e.clientY - rect.top) * canvas.height / rect.height] as const;
  }

  canvas.onpointerdown = e => {
    if (active !== undefined || e.button !== 0) return;
    active = e.pointerId;
    canvas.setPointerCapture(active);
    ctx.beginPath();
    ctx.moveTo(...point(e));
    stroke(e);
  };
  function stroke(e: PointerEvent) {
    if (active !== e.pointerId) return;
    ctx.lineTo(...point(e));
    ctx.stroke();
    ctx.beginPath();
    ctx.moveTo(...point(e));
  }
  canvas.onpointermove = stroke;
  canvas.onpointerup = canvas.onpointercancel = canvas.onlostpointercapture = e => {
    if (active === e.pointerId) active = undefined;
  };
  return { canvas, clear, hint, exportPng: () => canvasPng(canvas) };
}
