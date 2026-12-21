import { expect, test } from "vitest";
import { media } from "./test-support";
import { pillBar } from "./pill-bar";

test.each([true, false])("cross the threshold both ways, reduced %s", reduce => {
  const motion = media(reduce);
  const bar = document.createElement("header"), scroller = document.createElement("div");
  const handle = pillBar(bar, scroller);
  const scroll = (y: number) => { scroller.scrollTop = y; scroller.dispatchEvent(new Event("scroll")); };
  scroll(24);
  expect(bar.classList.contains("is-pill")).toBe(false);
  scroll(25);
  expect(bar.classList.contains("is-pill")).toBe(true);
  expect(bar.classList.contains("still")).toBe(reduce);
  motion.set(true);
  expect(bar.classList.contains("still")).toBe(true);
  scroll(24);
  expect(bar.classList.contains("is-pill")).toBe(false);
  handle.destroy();
  scroll(100);
  expect(bar.className).toBe("");
});
