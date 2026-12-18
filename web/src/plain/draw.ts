import { canvasPng } from "../api/png";

export function drawing() {
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = 512;
  canvas.setAttribute("aria-label", "Draw your face");
  canvas.style.touchAction = "none";
  const ctx = canvas.getContext("2d")!;
  ctx.lineWidth = 6;
  ctx.lineCap = ctx.lineJoin = "round";
  let active: number | undefined;

  const clear = document.createElement("button");
  clear.textContent = "Clear";
  clear.onclick = () => {
    active = undefined;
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
  return { canvas, clear, exportPng: () => canvasPng(canvas) };
}
