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

  test(`the take-back bar never cuts through a card label: ${name}`, async ({ page }) => {
    await page.setViewportSize(viewport);
    await makeCards(page);
    await page.evaluate(() => scrollTo(0, 0));
    const bar = (await page.locator(".workshop .actions").boundingBox())!;
    const wall = (await page.locator(".card-wall").boundingBox())!;
    const shadow = 4;
    expect(bar.x).toBeLessThanOrEqual(wall.x);
    expect(bar.x + bar.width).toBeGreaterThanOrEqual(wall.x + wall.width + shadow);
    expect(Math.round(bar.y + bar.height)).toBe(viewport.height);
    // It must not make the page scroll sideways, and the last card must clear it at the end.
    expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
    await page.evaluate(() => scrollTo(0, document.body.scrollHeight));
    const last = (await page.locator(".card-wall li").last().boundingBox())!;
    expect(last.y + last.height + shadow).toBeLessThanOrEqual((await page.locator(".workshop .actions").boundingBox())!.y);
  });
}
