import { expect, test, vi } from "vitest";
import { durations } from "../base/tokens.gen";
import { createHoldButton } from "./hold-button";
import { media } from "./test-support";

function setup(holdMs?: number) {
  const motion = media();
  const button = document.createElement("button");
  document.body.append(button);
  const onConfirm = vi.fn();
  const { destroy } = createHoldButton(button, { holdMs, onConfirm });
  const pointer = (type: string, pointerId = 1, clientX = 0) =>
    button.dispatchEvent(new PointerEvent("pointer" + type, { pointerId, clientX }));
  const key = (type: string, key: string, repeat = false) =>
    button.dispatchEvent(new KeyboardEvent("key" + type, { key, repeat, bubbles: true }));
  const second = () => button.nextElementSibling as HTMLButtonElement | null;
  return { button, motion, onConfirm, destroy, pointer, key, second };
}

test.each(["up", "leave", "cancel"])("pointer%s before the deadline resets progress", type => {
  const s = setup();
  s.pointer("down");
  vi.advanceTimersByTime(599);
  s.pointer(type);
  vi.advanceTimersByTime(600);
  expect(s.onConfirm).not.toHaveBeenCalled();
  expect(s.second()).toBeNull();
  expect(s.button.querySelector("rect")?.style.strokeDashoffset).toBe("1");
  s.destroy();
});

test("show progress and confirm once per full hold, ignoring other pointers", () => {
  const s = setup();
  expect(s.button.textContent).toBe("Hold to take it back");
  s.pointer("down");
  s.pointer("up", 2);
  vi.advanceTimersByTime(599);
  expect(s.onConfirm).not.toHaveBeenCalled();
  const offset = Number(s.button.querySelector("rect")?.style.strokeDashoffset);
  expect(offset).toBeGreaterThan(0);
  expect(offset).toBeLessThan(1);
  vi.advanceTimersByTime(1);
  expect(s.onConfirm).toHaveBeenCalledOnce();
  vi.advanceTimersByTime(600);
  s.pointer("up");
  s.button.dispatchEvent(new MouseEvent("click", { detail: 1 }));
  expect(s.second()).toBeNull();
  s.pointer("down");
  vi.advanceTimersByTime(durations.holdConfirm);
  expect(s.onConfirm).toHaveBeenCalledTimes(2);
  s.destroy();
});

test.each([" ", "Enter"])("key %s ignores repeats and cancels on keyup", key => {
  const s = setup(300);
  s.key("down", key);
  vi.advanceTimersByTime(299);
  s.key("up", key);
  vi.advanceTimersByTime(1);
  s.key("down", key);
  vi.advanceTimersByTime(150);
  s.key("down", key, true);
  vi.advanceTimersByTime(149);
  expect(s.onConfirm).not.toHaveBeenCalled();
  vi.advanceTimersByTime(1);
  s.key("down", key, true);
  vi.advanceTimersByTime(300);
  expect(s.onConfirm).toHaveBeenCalledOnce();
  s.destroy();
});

test("a short tap offers a separate one-shot confirmation only below 150 ms", () => {
  const s = setup();
  for (const ms of [150, 149]) {
    s.pointer("down");
    vi.advanceTimersByTime(ms);
    s.pointer("up");
    expect(!!s.second()).toBe(ms < 150);
  }
  expect(s.onConfirm).not.toHaveBeenCalled();
  const confirm = s.second()!;
  expect(confirm.textContent).toBe("Confirm");
  expect(document.activeElement).toBe(confirm);
  confirm.click();
  confirm.click();
  expect(s.onConfirm).toHaveBeenCalledOnce();
  expect(document.activeElement).toBe(s.button);
  s.destroy();
  vi.advanceTimersByTime(1);
});

test("switch click offers Confirm until Escape or timeout and returns focus", () => {
  const s = setup();
  s.button.click();
  expect(s.second()?.textContent).toBe("Confirm");
  s.second()!.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
  expect(s.second()).toBeNull();
  expect(document.activeElement).toBe(s.button);
  s.button.click();
  vi.advanceTimersByTime(4999);
  expect(s.second()).toBeTruthy();
  vi.advanceTimersByTime(1);
  expect(s.second()).toBeNull();
  expect(document.activeElement).toBe(s.button);
  expect(s.onConfirm).not.toHaveBeenCalled();
  s.destroy();
  vi.advanceTimersByTime(1);
});

test("use steps at press time, cancel captured movement outside and stop on destroy", () => {
  const s = setup();
  s.motion.set(true);
  s.button.getBoundingClientRect = () => new DOMRect(0, 0, 100, 50);
  s.pointer("down");
  vi.advanceTimersByTime(170);
  const ring = s.button.querySelector("rect")!;
  expect(ring.style.strokeDashoffset).toBe("0.75");
  vi.advanceTimersByTime(80);
  expect(ring.style.strokeDashoffset).toBe("0.75");
  s.pointer("move", 1, 101);
  vi.advanceTimersByTime(600);
  s.pointer("down");
  s.destroy();
  s.button.click();
  s.key("down", "Enter");
  vi.advanceTimersByTime(600);
  expect(s.onConfirm).not.toHaveBeenCalled();
  expect(s.second()).toBeNull();
  expect(s.button.querySelector("svg")).toBeNull();
});

test("destroy removes the extra button, its activation and its timeout", () => {
  const s = setup();
  s.button.click();
  const confirm = s.second()!;
  s.destroy();
  confirm.click();
  expect(s.second()).toBeNull();
  expect(s.onConfirm).not.toHaveBeenCalled();
  vi.advanceTimersByTime(1);
});

test("expiry and Escape return focus only when Confirm still has it", () => {
  const s = setup();
  // Placed before the hold button, so second() still finds Confirm right after it.
  const elsewhere = document.createElement("button");
  document.body.prepend(elsewhere);
  s.button.click();
  elsewhere.focus();
  vi.advanceTimersByTime(5000);
  expect(s.second()).toBeNull();
  expect(document.activeElement).toBe(elsewhere);
  s.button.click();
  elsewhere.focus();
  elsewhere.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
  expect(s.second()).toBeNull();
  expect(document.activeElement).toBe(elsewhere);
  s.destroy();
  vi.advanceTimersByTime(1);
});

test("destroy clears a Confirm that a parent already removed", () => {
  const s = setup();
  s.button.click();
  const confirm = s.second()!;
  confirm.remove();
  s.destroy();
  confirm.click();
  expect(s.onConfirm).not.toHaveBeenCalled();
  // A 1 ms flush, as in the other tests; a leftover 5 s expiry would still be counted after it.
  vi.advanceTimersByTime(1);
});
