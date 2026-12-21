import { durations } from "../base/tokens.gen";
import { reducedMotion } from "./motion";
import { words } from "./words";
import "./hold-button.css";

type Options = { holdMs?: number; label?: string; onConfirm(): void };

// These are input limits, independent of the animation and of a custom hold time.
const tapLimit = 150;
const confirmWindow = 5000;

export function createHoldButton(button: HTMLButtonElement, {
  holdMs = durations.holdConfirm, label = words.hold.guide, onConfirm,
}: Options) {
  const events = new AbortController();
  const { signal } = events;
  const original = [...button.childNodes];
  const type = button.getAttribute("type");
  const hadHold = button.classList.contains("hold");
  button.type = "button";
  button.classList.add("hold", "hold-button");
  button.innerHTML = '<svg aria-hidden="true"><rect width="100%" height="100%" rx="11" pathLength="1"/></svg>';
  button.append(label);
  const ring = button.querySelector("rect")!;
  const confirm = document.createElement("button");
  confirm.type = "button";
  confirm.textContent = words.hold.confirm;
  let active: string | number | undefined;
  let timer: number, frame: number, expiry: number, start: number;
  let completed = false;

  function dismiss(focus = true) {
    window.clearTimeout(expiry);
    confirm.onclick = null;
    if (!confirm.parentNode) return;
    // Return focus only from Confirm itself, never from a control the visitor moved to.
    const owned = document.activeElement === confirm;
    confirm.remove();
    if (focus && owned) button.focus();
  }

  function offer() {
    if (active !== undefined || button.disabled) return;
    dismiss(false);
    button.after(confirm);
    confirm.onclick = () => {
      dismiss();
      if (!button.disabled) onConfirm();
    };
    expiry = window.setTimeout(dismiss, confirmWindow);
    confirm.focus();
  }

  function reset() {
    window.clearTimeout(timer);
    window.cancelAnimationFrame(frame);
    active = undefined;
    ring.style.strokeDashoffset = "1";
  }

  function begin(input: number | string) {
    if (active !== undefined || button.disabled) return;
    dismiss(false);
    active = input;
    completed = false;
    start = performance.now();
    function paint() {
      const fraction = Math.min(1, (performance.now() - start) / holdMs);
      const fill = reducedMotion()?.matches ? Math.floor(fraction * 4) / 4 : fraction;
      ring.style.strokeDashoffset = String(1 - fill);
      frame = window.requestAnimationFrame(paint);
    }
    paint();
    timer = window.setTimeout(() => {
      window.cancelAnimationFrame(frame);
      if (button.disabled) return reset();
      completed = true;
      ring.style.strokeDashoffset = "0";
      onConfirm();
    }, holdMs);
  }

  button.addEventListener("pointerdown", e => {
    if (e.button === 0) begin(e.pointerId);
  }, { signal });
  // Touch can capture the pointer implicitly and suppress pointerleave.
  button.addEventListener("pointermove", e => {
    if (e.pointerId !== active) return;
    const box = button.getBoundingClientRect();
    if (e.clientX < box.left || e.clientX > box.right ||
        e.clientY < box.top || e.clientY > box.bottom) reset();
  }, { signal });
  for (const name of ["pointerleave", "pointercancel", "lostpointercapture"] as const) {
    button.addEventListener(name, e => { if (e.pointerId === active) reset(); }, { signal });
  }
  button.addEventListener("pointerup", e => {
    if (e.pointerId !== active) return;
    const tap = !completed && performance.now() - start < tapLimit;
    reset();
    if (tap) offer();
  }, { signal });
  button.addEventListener("keydown", e => {
    if (e.key !== " " && e.key !== "Enter") return;
    e.preventDefault();
    if (!e.repeat) begin(e.key);
  }, { signal });
  button.addEventListener("keyup", e => {
    if (active === e.key) {
      e.preventDefault();
      reset();
    }
  }, { signal });
  button.addEventListener("click", e => { if (e.detail === 0) offer(); }, { signal });
  button.addEventListener("blur", reset, { signal });
  window.addEventListener("blur", reset, { signal });
  window.addEventListener("keydown", e => {
    if (e.key === "Escape") { reset(); dismiss(); }
  }, { signal });
  return {
    destroy() {
      events.abort();
      reset();
      dismiss(false);
      button.replaceChildren(...original);
      button.classList.remove("hold-button");
      if (!hadHold) button.classList.remove("hold");
      if (type === null) button.removeAttribute("type");
      else button.setAttribute("type", type);
    },
  };
}
