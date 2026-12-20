import { expect, test, vi } from "vitest";
import { durations as d } from "../base/tokens.gen";
import { media } from "./test-support";
import { snowButton } from "./snow-button";

function setup(reduce = false, icicles = false) {
  const motion = media(reduce);
  const button = document.createElement("button");
  button.textContent = "Make cards";
  button.getBoundingClientRect = () => new DOMRect(10, 10, 100, 50);
  const handle = snowButton(button, { icicles, random: () => 0 });
  const send = (type: string, pointerType = "mouse") =>
    button.dispatchEvent(new PointerEvent(type, { pointerType, clientX: 34, clientY: 25 }));
  return { button, motion, send, ...handle };
}

test("hover delays the label and clears a pending change on leave", () => {
  const { button, send, destroy } = setup();
  expect(button.querySelector("svg mask")).toBeTruthy();
  send("pointerenter");
  expect(button.classList.contains("filled")).toBe(true);
  vi.advanceTimersByTime(d.fillLabelDelay - 1);
  expect(button.classList.contains("ink-label")).toBe(false);
  vi.advanceTimersByTime(1);
  expect(button.classList.contains("ink-label")).toBe(true);
  send("pointerleave");
  expect(button.classList.contains("filled")).toBe(false);
  vi.advanceTimersByTime(d.fillLabelDelay);
  expect(button.classList.contains("ink-label")).toBe(false);
  send("pointerenter");
  destroy();
  send("pointerenter");
  expect(button.outerHTML).toBe("<button>Make cards</button>");
});

test("touch starts at the finger, keyboard presses release on blur", () => {
  const { button, send, destroy } = setup();
  send("pointerdown", "touch");
  expect(button.classList.contains("pressed")).toBe(true);
  expect(button.querySelector<HTMLElement>(".snow-fill")!.style.transformOrigin).toBe("24px 15px");
  send("pointerup", "touch");
  expect(button.classList.contains("pressed")).toBe(false);
  button.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter" }));
  expect(button.classList.contains("pressed")).toBe(true);
  button.dispatchEvent(new Event("blur"));
  expect(button.classList.contains("pressed")).toBe(false);
  destroy();
});

test("icicles rest, grow, drop and stop live", () => {
  const { button, motion, destroy } = setup(false, true);
  expect(button.querySelectorAll(".icicle")).toHaveLength(3);
  const first = button.querySelector(".icicle")!;
  vi.advanceTimersByTime(d.icicleRestMin - 1);
  expect(first.className).toBe("icicle");
  vi.advanceTimersByTime(1);
  expect(first.classList.contains("growing")).toBe(true);
  vi.advanceTimersByTime(d.icicleGrowMin);
  expect(first.classList.contains("dropping")).toBe(true);
  vi.advanceTimersByTime(d.fillFall);
  expect(first.className).toBe("icicle");
  motion.set(true);
  expect(vi.getTimerCount()).toBe(0);
  motion.set(false);
  expect(vi.getTimerCount()).toBeGreaterThan(0);
  destroy();
  expect(button.children.length).toBe(0);
});

test("reduced changes colour immediately with no press or drip", () => {
  const { button, send, destroy } = setup(true, true);
  send("pointerenter");
  send("pointerdown");
  expect(button.classList.contains("ink-label")).toBe(true);
  expect(button.classList.contains("pressed")).toBe(false);
  expect(vi.getTimerCount()).toBe(0);
  destroy();
});
