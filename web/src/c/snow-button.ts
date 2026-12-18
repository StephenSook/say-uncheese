import { durations as d } from "../base/tokens.gen";
import { reducedMotion, watchMotion } from "./motion";
import "./snow-button.css";

let serial = 0;
function icicle(button: HTMLElement, left: number, random: () => number) {
  const ice = document.createElement("span");
  ice.className = "icicle";
  ice.setAttribute("aria-hidden", "true");
  ice.style.left = left + "%";
  ice.style.height = 9 + random() * 7 + "px";
  button.append(ice);
  const between = (min: number, max: number) => min + random() * (max - min);
  let timer: number;
  function cycle() {
    ice.className = "icicle";
    if (reducedMotion()?.matches) return;
    timer = window.setTimeout(() => {
      const grow = between(d.icicleGrowMin, d.icicleGrowMax);
      ice.style.setProperty("--grow", grow + "ms");
      ice.classList.add("growing");
      timer = window.setTimeout(() => {
        ice.className = "icicle dropping";
        timer = window.setTimeout(cycle, d.fillFall);
      }, grow);
    }, between(d.icicleRestMin, d.icicleRestMax));
  }
  return {
    reset() { window.clearTimeout(timer); cycle(); },
    destroy() { window.clearTimeout(timer); ice.remove(); },
  };
}

export function snowButton(button: HTMLButtonElement, { icicles = false, random = Math.random } = {}) {
  const hadClass = button.hasAttribute("class");
  const mask = "snow-drift-" + ++serial;
  const fill = document.createElement("span");
  fill.className = "snow-fill";
  fill.setAttribute("aria-hidden", "true");
  fill.innerHTML = `<svg viewBox="0 0 120 120" preserveAspectRatio="none">
    <mask id="${mask}"><path d="M0 8 Q14 0 31 6 T65 5 T95 6 Q110 9 120 2 V120 H0Z"/></mask>
    <rect width="120" height="120" mask="url(#${mask})"/></svg>`;
  button.classList.add("snow-button");
  button.prepend(fill);
  const count = icicles ? 3 + Math.min(2, Math.floor(random() * 3)) : 0;
  const drops = Array.from({ length: count }, (_, i) =>
    icicle(button, 16 + i * 66 / (count - 1) + random() * 4, random));
  let timer: number;
  let filled = false;
  function paint(next: boolean) {
    filled = next && !button.disabled;
    button.classList.toggle("filled", filled);
    window.clearTimeout(timer);
    const label = () => button.classList.toggle("ink-label", filled);
    if (reducedMotion()?.matches) label();
    else timer = window.setTimeout(label, d.fillLabelDelay);
  }
  const unwatch = watchMotion(still => {
    button.classList.toggle("still", still);
    if (still) {
      button.classList.remove("pressed");
      paint(filled);
    }
    drops.forEach(drop => drop.reset());
  });
  const events = new AbortController();
  const { signal } = events;
  function press() {
    if (!button.disabled && !reducedMotion()?.matches) button.classList.add("pressed");
  }
  function release() { button.classList.remove("pressed"); }
  function leave() { release(); paint(false); }
  button.addEventListener("pointerenter", e => {
    if (e.pointerType === "touch") return;
    fill.style.transformOrigin = "";
    button.classList.remove("touch-fill");
    paint(true);
  }, { signal });
  button.addEventListener("pointerdown", e => {
    if (e.button !== 0 || button.disabled) return;
    if (e.pointerType === "touch") {
      const box = button.getBoundingClientRect();
      fill.style.transformOrigin = (e.clientX - box.left) + "px " + (e.clientY - box.top) + "px";
      button.classList.add("touch-fill");
      paint(true);
    }
    press();
  }, { signal });
  button.addEventListener("pointerup", e => {
    release();
    if (e.pointerType === "touch") paint(false);
  }, { signal });
  for (const type of ["pointerleave", "pointercancel", "blur"]) button.addEventListener(type, leave, { signal });
  button.addEventListener("keydown", e => {
    if (e.key === " " || e.key === "Enter") press();
  }, { signal });
  button.addEventListener("keyup", release, { signal });
  return {
    destroy() {
      events.abort();
      unwatch();
      window.clearTimeout(timer);
      drops.forEach(drop => drop.destroy());
      fill.remove();
      button.classList.remove("snow-button", "still", "pressed", "filled", "ink-label", "touch-fill");
      if (!hadClass && !button.className) button.removeAttribute("class");
    },
  };
}
