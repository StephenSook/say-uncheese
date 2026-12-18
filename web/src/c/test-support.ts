import { afterEach, expect, vi } from "vitest";

export function media(reduce = false, fine = true) {
  vi.useFakeTimers();
  function query(matches: boolean) {
    const list = Object.assign(new EventTarget(), {
      matches,
      set(next: boolean) { list.matches = next; list.dispatchEvent(new Event("change")); },
    });
    const add = vi.spyOn(list, "addEventListener");
    const remove = vi.spyOn(list, "removeEventListener");
    checks.push(() => {
      for (const [name, listener] of add.mock.calls) expect(remove).toHaveBeenCalledWith(name, listener);
    });
    return list;
  }
  const motion = query(reduce), pointer = query(fine);
  vi.stubGlobal("matchMedia", (q: string) => q.includes("reduced-motion") ? motion : pointer);
  return Object.assign(motion, { pointer });
}

const checks: (() => void)[] = [];
afterEach(() => {
  try {
    checks.splice(0).forEach(check => check());
    if (vi.isFakeTimers()) expect(vi.getTimerCount()).toBe(0);
  } finally {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    vi.useRealTimers();
    document.body.replaceChildren();
  }
});

export function event(name: import("../api/events").WorkshopEvent["name"], data: Record<string, unknown>, seq = 1) {
  return { name, data, seq, time: new Date().toISOString() };
}
