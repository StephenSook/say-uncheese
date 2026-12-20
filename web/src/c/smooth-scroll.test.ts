import { expect, test, vi } from "vitest";
import { media } from "./test-support";
import { startSmoothScroll } from "./smooth-scroll";

const lenis = vi.hoisted(() => ({
  create: vi.fn(), stop: vi.fn(), start: vi.fn(), destroy: vi.fn(),
}));
vi.mock("lenis", () => ({ default: class {
  constructor(options: unknown) { lenis.create(options); }
  start = lenis.start;
  stop = lenis.stop;
  destroy = lenis.destroy;
} }));

test.each([[true, true], [false, false], [true, false]])("no smoother with reduced=%s fine=%s", (reduce, fine) => {
  vi.clearAllMocks();
  media(reduce, fine);
  const handle = startSmoothScroll();
  handle.stop();
  handle.start();
  handle.destroy();
  expect(lenis.create).not.toHaveBeenCalled();
});

test("smooth wheel, pause, resume, and tear down on live preference changes", () => {
  vi.clearAllMocks();
  const motion = media();
  const match = vi.spyOn(window, "matchMedia");
  const handle = startSmoothScroll();
  expect(match).toHaveBeenCalledWith("(hover: hover) and (pointer: fine)");
  expect(lenis.create).toHaveBeenCalledWith({ lerp: .1, smoothWheel: true, autoRaf: true });
  handle.stop();
  handle.start();
  expect(lenis.stop).toHaveBeenCalledOnce();
  expect(lenis.start).toHaveBeenCalledOnce();
  motion.set(true);
  expect(lenis.destroy).toHaveBeenCalledOnce();
  motion.set(false);
  expect(lenis.create).toHaveBeenCalledTimes(2);
  motion.pointer.set(false);
  expect(lenis.destroy).toHaveBeenCalledTimes(2);
  handle.destroy();
  motion.pointer.set(true);
  expect(lenis.create).toHaveBeenCalledTimes(2);
});
