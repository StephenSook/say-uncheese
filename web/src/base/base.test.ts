import { readdirSync, readFileSync } from "node:fs";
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
  // Vite copies public/ into the built site as-is, so the licence ships beside the fonts.
  const licenses = read("public/OFL.txt");
  for (const [name, pkg] of [
    ["Protest Riot", "@fontsource/protest-riot"],
    ["Shantell Sans Variable", "@fontsource-variable/shantell-sans"],
  ] as const) {
    const original = read("node_modules/" + pkg + "/LICENSE");
    expect(licenses).toContain(name + "\n\n```text\n" + original + "```");
  }
  expect(licenses).toContain("SIL Open Font License");
});

test("only local Latin and extended Latin font files can load", () => {
  const fonts = read("src/base/fonts.ts");
  const css = base() + read("../design/generated/tokens.css");
  expect(fonts + css).not.toMatch(/https?:\/\//i);
  expect(css.match(/@import[^;]+;/g)).toEqual(['@import "../../../design/generated/tokens.css";']);
  const withoutGrain = css.replace(/url\("data:image\/svg\+xml,[^"]+"\)/, "");
  expect(withoutGrain).not.toMatch(/url\(/i);
  const imports = Array.from(fonts.matchAll(/(?:from|import)\s+["']([^"']+)["']/g), m => m[1]!);
  const files = imports.filter(path => !path.endsWith("/unicode.json"));
  expect(files.sort()).toEqual([
    "@fontsource-variable/shantell-sans/files/shantell-sans-latin-ext-full-normal.woff2",
    "@fontsource-variable/shantell-sans/files/shantell-sans-latin-full-normal.woff2",
    "@fontsource/protest-riot/files/protest-riot-latin-400-normal.woff2",
    "@fontsource/protest-riot/files/protest-riot-latin-ext-400-normal.woff2",
  ]);
  for (const file of files) {
    expect(readFileSync("node_modules/" + file).subarray(0, 4).toString()).toBe("wOF2");
  }
});

test("every control gets visible focus on both surfaces and links and buttons have room", () => {
  const css = base();
  const controls = "a, button, input, select, textarea, [tabindex=\"0\"]";
  const focus = ":is(" + controls + "):focus-visible";
  const rule = (selector: string) => {
    const start = css.indexOf(selector + " {");
    expect(start, selector).toBeGreaterThanOrEqual(0);
    return css.slice(start, css.indexOf("}", start));
  };
  expect(rule(focus)).toContain("outline: 3px solid var(--c-ink-chimney)");
  expect(rule(focus)).toContain("outline-offset: 3px");
  expect(rule(focus)).toContain("box-shadow: 0 0 0 3px var(--c-gold-tinsel)");
  expect(rule(".on-dark " + focus)).toContain("outline: 3px solid var(--c-gold-tinsel)");
  // The app moves focus to a heading. Nobody can tab to it, so it gets no ring.
  expect(rule('[tabindex="-1"]:focus')).toContain("outline: none");
  expect(rule("button, a")).toContain("min-width: 44px");
  expect(rule("button, a")).toContain("min-height: 44px");
});

test("reduced motion covers animations and transitions, including pseudo-elements", () => {
  const block = base().split("@media (prefers-reduced-motion: reduce)")[1];
  expect(block).toContain("*, *::before, *::after");
  expect(block).toContain("animation-duration: 0.01ms !important");
  expect(block).toContain("transition-duration: 0.01ms !important");
});

test("only the hold button stops touch scrolling", () => {
  const css = base().replace(/\/\*[\s\S]*?\*\//g, "");
  const blocks = Array.from(css.matchAll(/([^{}]+)\{([^}]*)\}/g), m => [m[1]!.trim(), m[2]!] as const);
  const stopping = blocks.filter(([, body]) => /touch-action:\s*none/.test(body)).map(([sel]) => sel);
  expect(stopping).toEqual(["button.hold"]);
  expect(read("src/plain/takeback.ts")).toContain('button.className = "hold";');
});

test("reduced motion also clears delays and smooth scrolling", () => {
  const reduced = base().split("@media (prefers-reduced-motion: reduce)")[1] ?? "";
  for (const rule of ["animation-delay: 0s !important", "transition-delay: 0s !important", "scroll-behavior: auto !important"]) {
    expect(reduced).toContain(rule);
  }
});

test("base and components use only palette colours", () => {
  const { palette } = JSON.parse(read("../design/tokens.json"));
  const allowed = new Set(Object.values<{ hex: string }>(palette).map(v => v.hex));
  const files = readdirSync("src/c", { recursive: true, encoding: "utf8" })
    .filter(path => /\.(css|ts|svg)$/.test(path)).map(path => "src/c/" + path);
  expect(files.some(path => path.endsWith(".ts"))).toBe(true);
  expect(files.some(path => path.endsWith(".css"))).toBe(true);
  const style = document.createElement("span").style;
  for (const path of ["src/base/base.css", ...files]) {
    const code = read(path).replace(/\/\*[\s\S]*?\*\//g, "").replace(/url\("data:image\/svg\+xml,[^"]+"\)/g, "");
    for (const hex of code.match(/#[\da-f]{3,8}\b/gi) ?? []) {
      expect.soft(!path.endsWith(".css") && allowed.has(hex.toLowerCase()), path + " " + hex).toBe(true);
    }
    expect(code, path).not.toMatch(/\b(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch|color|color-mix)\(/i);
    for (const [, name] of code.matchAll(/--c-([\w-]+)/g)) expect(palette, path).toHaveProperty(name!);
    // Let the browser recognise named colours, including those in shorthand declarations.
    const words = path.endsWith(".css") ? (code.match(/:[^;{}]+(?=[;}])/g) ?? []).join(" ") : (code.match(/["'][a-z]+["']/gi) ?? []).join(" ");
    for (const word of new Set(words.match(/[a-z-]+/gi))) {
      if (["canvas", "inherit", "initial", "unset", "none"].includes(word)) continue;
      style.color = "";
      style.color = word;
      expect(style.color, path + " " + word).not.toMatch(/^(?:rgb|transparent|[a-z]+$)/i);
    }
  }
});
