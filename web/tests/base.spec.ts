import { expect, test, type Locator } from "@playwright/test";

// Reduced motion keeps a 0.01 ms transition on every property, so a focus change finishes on
// the next frame. Read the ring only after the element's transitions settle.
async function settled(element: Locator) {
  await element.evaluate(el => Promise.all(el.getAnimations().map(animation => animation.finished)));
}

test("the drawing screen loads its body font and shows keyboard focus", async ({ page }) => {
  await page.goto("/");
  const drawing = page.getByLabel("Draw your face");
  await expect(drawing).toBeVisible();
  const loaded = await page.evaluate(async () => {
    await document.fonts.ready;
    const body = await document.fonts.load('16px "Shantell Sans Variable"', "Draw");
    const display = await document.fonts.load('32px "Protest Riot"', "Draw");
    return body.length > 0 && display.length > 0 &&
      document.fonts.check('16px "Shantell Sans Variable"') && document.fonts.check('32px "Protest Riot"');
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
    await settled(focused);
    const { width, height, ring } = await focused.evaluate(element => {
      const { width, height } = element.getBoundingClientRect();
      const style = getComputedStyle(element);
      // Our ring, not the browser default: 3 px ink outline plus a 3 px tinsel ring.
      return {
        width,
        height,
        ring: {
          outline: `${style.outlineStyle} ${style.outlineWidth} ${style.outlineColor}`,
          tinsel: style.boxShadow.includes("rgb(246, 185, 59)"),
        },
      };
    });
    expect(ring).toEqual({ outline: "solid 3px rgb(28, 21, 18)", tinsel: true });
    expect(width).toBeGreaterThanOrEqual(44);
    expect(height).toBeGreaterThanOrEqual(44);
  }
});

test("on a dark surface the focus ring is tinsel", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByLabel("Draw your face")).toBeVisible();
  await page.evaluate(() => {
    const dark = document.createElement("div");
    dark.className = "on-dark";
    const button = document.createElement("button");
    button.textContent = "Test";
    dark.append(button);
    document.querySelector("main")!.append(dark);
  });
  const probe = page.locator("main .on-dark button");
  await probe.focus();
  await page.keyboard.press("Shift+Tab");
  await page.keyboard.press("Tab");
  await expect(probe).toBeFocused();
  await settled(probe);
  const style = await probe.evaluate(element => {
    const s = getComputedStyle(element);
    return `${s.outlineStyle} ${s.outlineWidth} ${s.outlineColor} ${s.boxShadow}`;
  });
  expect(style).toBe("solid 3px rgb(246, 185, 59) none");
});
