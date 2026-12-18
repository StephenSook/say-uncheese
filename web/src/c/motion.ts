export const reducedMotion = () => window.matchMedia?.("(prefers-reduced-motion: reduce)");

export function watchMotion(change: (reduce: boolean) => void) {
  const query = reducedMotion();
  const update = () => change(!!query?.matches);
  query?.addEventListener("change", update);
  update();
  return () => query?.removeEventListener("change", update);
}
