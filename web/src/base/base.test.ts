// @vitest-environment node
import { readFileSync } from "node:fs";
import { expect, test } from "vitest";

const read = (path: string) => readFileSync(path, "utf8");
const base = () => read("src/base/base.css");

test("the web entry loads the base once and lets the page font reach main", () => {
  const entry = read("src/main.ts");
  const html = read("index.html");
  expect(entry.match(/import "\.\/base\/fonts";/g)).toHaveLength(1);
  expect(entry.match(/import "\.\/base\/base\.css";/g)).toHaveLength(1);
  expect(html).toContain('<meta name="theme-color" content="#f4513f">');
  expect(html).not.toMatch(/system-ui/);
});

test("paper, ink and both typefaces come from the shared base", () => {
  const css = base();
  expect(css).toContain('@import "../../../design/generated/tokens.css"');
  expect(css).toContain("background-color: var(--c-paper-eggnog)");
  expect(css).toContain("color: var(--c-ink-chimney)");
  expect(css).toContain('font-family: "Shantell Sans Variable"');
  expect(css).toContain('font-variation-settings: "INFM" 0, "BNCE" 0');
  expect(css).toContain('font-family: "Protest Riot"');
  expect(css).toMatch(/\.outline\s*\{[^}]*3px solid var\(--c-ink-chimney\)/);
  expect(css).toMatch(/data:image\/svg\+xml,[^"]*feTurbulence/);
});

test("both bundled font licenses are present in full", () => {
  const licenses = read("src/base/OFL.txt");
  for (const [name, pkg] of [
    ["Protest Riot", "@fontsource/protest-riot"],
    ["Shantell Sans Variable", "@fontsource-variable/shantell-sans"],
  ] as const) {
    const original = read("node_modules/" + pkg + "/LICENSE");
    expect(licenses).toContain(name + "\n\n```text\n" + original + "```");
  }
  expect(licenses).toContain("SIL Open Font License");
});
