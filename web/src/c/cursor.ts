import { durations, reduced } from "../base/tokens.gen";
import { reducedMotion } from "./motion";
import "./cursor.css";

const pending = new WeakMap<HTMLElement, () => void>();

export function showSuccessCursor(root = document.documentElement) {
  pending.get(root)?.();
  root.setAttribute("data-cursor-success", "");
  const duration = (reducedMotion()?.matches ? reduced : durations).successCursor;
  const timer = window.setTimeout(destroy, duration);
  function destroy() {
    if (pending.get(root) !== destroy) return;
    window.clearTimeout(timer);
    pending.delete(root);
    root.removeAttribute("data-cursor-success");
  }
  pending.set(root, destroy);
  return { destroy };
}
