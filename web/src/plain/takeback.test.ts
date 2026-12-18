import { afterEach, expect, test, vi } from "vitest";
import { hold } from "./takeback";

afterEach(() => { vi.useRealTimers(); });

test.each([" ", "Enter", "pointer"])("hold %s for the full interval, cancel early releases", key => {
  vi.useFakeTimers();
  const confirm = vi.fn();
  const { button, hint } = hold(confirm);
  expect(hint.textContent).toBe("Press and hold");
  expect(button.getAttribute("aria-describedby")).toBe(hint.id);
  button.setPointerCapture = vi.fn();
  const send = (direction: string) => button.dispatchEvent(key === "pointer"
    ? new PointerEvent("pointer" + direction, { pointerId: 1 })
    : new KeyboardEvent("key" + direction, { key }));
  send("down");
  vi.advanceTimersByTime(599);
  send("up");
  vi.advanceTimersByTime(1);
  expect(confirm).not.toHaveBeenCalled();
  send("down");
  vi.advanceTimersByTime(599);
  expect(confirm).not.toHaveBeenCalled();
  vi.advanceTimersByTime(1);
  send("up");
  expect(confirm).toHaveBeenCalledOnce();
});
