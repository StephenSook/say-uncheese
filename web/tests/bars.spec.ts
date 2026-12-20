import { expect, test } from "@playwright/test";
import { makeCards } from "./workshop";

for (const [name, viewport] of [
  ["desktop", { width: 1440, height: 900 }],
  ["phone", { width: 390, height: 844 }],
] as const) {
  test(`the bars that stay in view are the same paper as the page: ${name}`, async ({ page }) => {
    await page.setViewportSize(viewport);
    await makeCards(page);
    const paper = (selector: string) => page.locator(selector).evaluate(node => {
      const style = getComputedStyle(node);
      return [style.backgroundColor, style.backgroundImage];
    });
    const [color, grain] = await paper("body");
    expect(grain).toContain("feTurbulence");
    // A layer behind the page would tint the page and not the bars, so both own the grain.
    expect(await paper(".pill-bar")).toEqual([color, grain]);
    expect(await paper(".workshop .actions")).toEqual([color, grain]);
    const frame = await page.locator(".pill-bar").evaluate(node => getComputedStyle(node).borderTopWidth);
    expect(frame).toBe("0px");
  });
}
