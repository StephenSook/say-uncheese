import Lenis from "lenis";
import "lenis/dist/lenis.css";
import { reducedMotion } from "./motion";

export function startSmoothScroll() {
  const pointer = window.matchMedia?.("(hover: hover) and (pointer: fine)");
  const motion = reducedMotion();
  if (!pointer?.matches || !motion || motion.matches) {
    return { stop() {}, start() {}, destroy() {} };
  }
  let instance: Lenis | undefined;
  let paused = false;
  const update = () => {
    if (!pointer.matches || motion.matches) {
      instance?.destroy();
      instance = undefined;
    } else if (!instance) {
      instance = new Lenis({ lerp: .1, smoothWheel: true, autoRaf: true });
      if (paused) instance.stop();
    }
  };
  pointer.addEventListener("change", update);
  motion.addEventListener("change", update);
  update();
  return {
    stop() { paused = true; instance?.stop(); },
    start() { paused = false; instance?.start(); },
    destroy() {
      pointer.removeEventListener("change", update);
      motion.removeEventListener("change", update);
      instance?.destroy();
      instance = undefined;
    },
  };
}
