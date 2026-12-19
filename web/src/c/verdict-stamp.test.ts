import { expect, test } from "vitest";
import { media } from "./test-support";
import { createStamp, type Verdict } from "./verdict-stamp";

const labels = {
  cut: "Stopped by OpenShell", denied: "Blocked", refused: "Refused",
  not_cut: "Not stopped", not_denied: "Not blocked", allowed: "Let back in",
  unchecked: "Not checked", none_open: "Nothing open",
  sent: "Sent (demo)", rebuilt: "Rebuilt", not_rebuilt: "Not rebuilt yet",
  unchanged: "Unchanged", changed: "Changed",
} satisfies Record<Verdict, string>;

test("each verdict has a seal, an icon and its own label", () => {
  media();
  const shapes = new Set<string>();
  for (const kind of Object.keys(labels) as Verdict[]) {
    const stamp = createStamp(kind);
    const { el } = stamp;
    document.body.append(el);
    expect(el.dataset.stamp).toBe(kind);
    expect(el.textContent).toBe(labels[kind]);
    expect(el.querySelectorAll("svg[aria-hidden=true] path")).toHaveLength(2);
    shapes.add(el.dataset.shape!);
    stamp.destroy();
    expect(el.isConnected).toBe(false);
  }
  expect(shapes).toEqual(new Set(["circle", "square", "ticket", "burst"]));
});

test("read motion at each landing and never replay it", () => {
  const motion = media();
  const first = createStamp("cut");
  expect(first.el.classList.contains("landing")).toBe(true);
  motion.set(true);
  const second = createStamp("sent");
  expect(second.el.classList.contains("landing")).toBe(false);
  motion.set(false);
  expect(second.el.classList.contains("landing")).toBe(false);
  first.destroy();
  second.destroy();
});
