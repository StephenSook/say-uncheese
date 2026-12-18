import { expect, test, vi } from "vitest";
import { durations as d } from "../base/tokens.gen";
import { boilMarks } from "./boil-marks";
import { media } from "./test-support";

const svg = () => document.createElementNS("http://www.w3.org/2000/svg", "svg");

test("four marks use three stable outlines each and stop on live reduction", () => {
  const motion = media();
  const root = svg();
  const handle = boilMarks(root, ["snowflake", "star", "swash", "arrow"]);
  const paths = () => Array.from(root.querySelectorAll(".boil-ink"), path => path.getAttribute("d"));
  const first = paths();
  expect(first).toHaveLength(4);
  for (const path of first) expect(path).toMatch(/^M.+Z$/);
  vi.advanceTimersByTime(d.marksBoil - 1);
  expect(paths()).toEqual(first);
  vi.advanceTimersByTime(1);
  const second = paths();
  vi.advanceTimersByTime(d.marksBoil);
  expect(new Set([first[0], second[0], paths()[0]]).size).toBe(3);
  vi.advanceTimersByTime(d.marksBoil);
  expect(paths()).toEqual(first);
  vi.advanceTimersByTime(d.marksBoil);
  motion.set(true);
  expect(paths()).toEqual(first);
  expect(vi.getTimerCount()).toBe(0);
  handle.destroy();
  expect(root.childElementCount).toBe(0);
});

test("enter once, disconnect on destroy and keep reduced marks static", () => {
  const motion = media(true);
  const root = svg();
  const disconnect = vi.fn();
  let enter!: (entries: Partial<IntersectionObserverEntry>[]) => void;
  vi.stubGlobal("IntersectionObserver", class {
    constructor(fn: typeof enter) { enter = fn; }
    observe() {}
    unobserve() {}
    disconnect = disconnect;
  });
  const handle = boilMarks(root, [{ kind: "arrow", seed: 9 }]);
  const group = root.querySelector("g")!;
  const initial = root.querySelector(".boil-ink")!.getAttribute("d");
  expect(group.classList.contains("drawing")).toBe(false);
  expect(vi.getTimerCount()).toBe(0);
  motion.set(false);
  enter([{ target: group, isIntersecting: true }]);
  expect(group.classList.contains("drawing")).toBe(true);
  expect(group.querySelectorAll("mask path[pathLength='1']")).toHaveLength(2);
  handle.destroy();
  expect(disconnect).toHaveBeenCalled();
  motion.set(true);
  const again = boilMarks(root, [{ kind: "arrow", seed: 9 }]);
  expect(root.querySelector(".boil-ink")!.getAttribute("d")).toBe(initial);
  again.destroy();
});
