import { readFileSync } from "node:fs";
import { expect, test } from "vitest";

test("use palette fills, ink outlines and hard shadows without overriding the focus ring", () => {
  const { palette } = JSON.parse(readFileSync("../design/tokens.json", "utf8"));
  const css = readFileSync("src/app/app.css", "utf8");
  const colors = Array.from(css.matchAll(/var\(--c-([\w-]+)\)/g), match => match[1]!);
  expect(colors).toContain("ink-chimney");
  for (const name of colors) expect(palette).toHaveProperty(name);
  expect(css).not.toMatch(/#[\da-f]{3,8}\b|\b(?:rgba?|hsla?|color-mix)\(/i);
  expect(css).toContain("3px solid var(--c-ink-chimney)");
  expect(css).toContain("min-height: 44px");
  expect(css).toContain(":not(:focus-visible)");
  const shadows = [...css.matchAll(/box-shadow:\s*([^;]+);/g)];
  expect(shadows.length).toBeGreaterThan(0);
  for (const [, value] of shadows) expect(value).toMatch(/^\d+px \d+px var\(--c-ink-chimney\)$/);
});
