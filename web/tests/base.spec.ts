import { expect, test } from "@playwright/test";

test("the drawing screen loads its body font and shows keyboard focus", async ({ page }) => {
  await page.goto("/");
  const drawing = page.getByLabel("Draw your face");
  await expect(drawing).toBeVisible();
  const loaded = await page.evaluate(async () => {
    await document.fonts.ready;
    const faces = await document.fonts.load('16px "Shantell Sans Variable"', "Draw");
    return faces.length > 0 && document.fonts.check('16px "Shantell Sans Variable"');
  });
  expect(loaded).toBe(true);

  const controls = page.locator(
    'main :is(a[href], button, input, select, textarea, [tabindex]):not([tabindex="-1"], :disabled)',
  ).filter({ visible: true });
  const stops = await controls.count();
  expect(stops).toBeGreaterThanOrEqual(3);
  for (let index = 0; index < stops; index++) {
    await page.keyboard.press("Tab");
    const focused = controls.nth(index);
    await expect(focused).toBeFocused();
    const { width, height, ring } = await focused.evaluate(element => {
      const { width, height } = element.getBoundingClientRect();
      const style = getComputedStyle(element);
      const outline = style.outlineStyle !== "none" && parseFloat(style.outlineWidth) > 0;
      const shadow = style.boxShadow !== "none" && /[1-9]\d*px/.test(style.boxShadow);
      return { width, height, ring: outline || shadow };
    });
    expect(ring).toBe(true);
    expect(width).toBeGreaterThanOrEqual(44);
    expect(height).toBeGreaterThanOrEqual(44);
  }
});
