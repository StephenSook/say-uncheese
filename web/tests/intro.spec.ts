import { expect, test, type Page } from "@playwright/test";

test.use({ reducedMotion: "no-preference" });

async function revisit(page: Page) {
  await page.reload();
  await page.locator(".draw-canvas").waitFor({ state: "attached" });
  // Check before a replay could finish and remove its own overlay.
  expect(await page.locator(".workshop-intro").count()).toBe(0);
  await expect(page.getByLabel("Draw your face")).toBeVisible();
}

test("play the intro once and hand focus to the drawing", async ({ page }) => {
  await page.goto("/");
  await expect(page.locator(".window-dive")).toBeVisible();
  const heading = page.getByRole("heading", { name: "Draw your face" });
  await expect(heading).toBeFocused();
  await revisit(page);
});

for (const exit of ["Skip", "Escape"]) {
  test(exit + " leaves the intro with focus on the drawing", async ({ page }) => {
    await page.goto("/");
    const skip = page.getByRole("button", { name: "Skip" });
    await expect(skip).toBeVisible();
    if (exit === "Skip") await skip.click();
    else await page.keyboard.press("Escape");
    await expect(page.getByRole("heading", { name: "Draw your face" })).toBeFocused();
    await expect(page.locator(".workshop-intro")).toHaveCount(0);
    await revisit(page);
  });
}
