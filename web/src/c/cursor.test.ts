import { readFileSync } from "node:fs";
import { expect, test, vi } from "vitest";
import { colors, durations, reduced } from "../base/tokens.gen";
import { showSuccessCursor } from "./cursor";
import { media } from "./test-support";

const read = (path: string) => readFileSync("src/c/" + path, "utf8");
test("all cursor rules stay inside the fine hover query, including text exceptions", () => {
  const style = document.createElement("style");
  style.textContent = read("cursor.css");
  document.head.append(style);
  const rules = style.sheet!.cssRules;
  expect(rules.length).toBe(1);
  const gate = rules[0] as CSSMediaRule;
  expect(gate.conditionText).toBe("(hover: hover) and (pointer: fine)");
  const css = Array.from(gate.cssRules, rule => rule.cssText).join(" ");
  for (const name of ["idle", "hover", "pressed", "success", "grab", "grabbing"]) {
    expect(css).toContain(name + ".svg");
  }
  expect(css).toMatch(/textarea.*cursor: text/);
  style.remove();
});

test.each(["idle", "hover", "pressed", "success", "grab", "grabbing"])("%s is a palette SVG", name => {
  const root = new DOMParser().parseFromString(read("cursors/" + name + ".svg"), "image/svg+xml").documentElement;
  expect(root.localName).toBe("svg");
  expect(root.getAttribute("viewBox")).toBe("0 0 32 32");
  for (const key of ["width", "height"]) expect(root.getAttribute(key)).toBe("32");
  expect(root.querySelector("path")).toBeTruthy();
  for (const el of [root, ...root.querySelectorAll("*")]) {
    for (const key of ["stroke", "fill"]) {
      if (el.hasAttribute(key)) expect([...Object.values(colors), "none"]).toContain(el.getAttribute(key));
    }
  }
});

test.each([true, false])("only an explicit call sets success, reduced %s", reduce => {
  media(reduce);
  const root = document.documentElement;
  const active = () => root.hasAttribute("data-cursor-success");
  expect(active()).toBe(false);
  const first = showSuccessCursor();
  vi.advanceTimersByTime((reduce ? reduced : durations).successCursor - 1);
  expect(active()).toBe(true);
  vi.advanceTimersByTime(1);
  expect(active()).toBe(false);
  const second = showSuccessCursor(root);
  first.destroy();
  expect(active()).toBe(true);
  second.destroy();
  expect(active()).toBe(false);
});
