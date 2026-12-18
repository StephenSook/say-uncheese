import { expect, type Page } from "@playwright/test";

export function stamp(page: Page, text: string) {
  return page.locator('[data-stamp="' + text + '"]');
}

export async function makeCards(page: Page) {
  await page.goto("/");
  const canvas = page.getByLabel("Draw your face");
  await expect(canvas).toBeVisible();
  const rect = await canvas.boundingBox();
  if (!rect) throw new Error("Drawing area is missing.");
  for (const [x, y, dx, dy] of [[160, 160, 15, 30], [330, 160, 15, 30], [160, 330, 180, 10]] as const) {
    await page.mouse.move(rect.x + x, rect.y + y);
    await page.mouse.down();
    await page.mouse.move(rect.x + x + dx, rect.y + y + dy, { steps: 6 });
    await page.mouse.up();
  }
  await page.getByRole("button", { name: "Make cards" }).click();
  await expect(stamp(page, "Has your photo")).toHaveCount(3);
  await expect(page.getByRole("listitem")).toHaveCount(3);
}

export async function takeBack(page: Page) {
  const button = page.getByRole("button", { name: "Hold to take it back" });
  await button.hover();
  const accepted = page.waitForResponse(r => r.url().endsWith("/takeback") && r.request().method() === "POST");
  await page.mouse.down();
  try {
    expect((await accepted).ok()).toBe(true);
  } finally {
    await page.mouse.up();
  }
}

export async function expectResult(page: Page) {
  await expect(stamp(page, "Stopped by OpenShell")).toHaveCount(1);
  await expect(stamp(page, "Refused")).toHaveCount(1);
  await expect(stamp(page, "Rebuilt")).toHaveCount(2);
  await expect(stamp(page, "Has your photo")).toHaveCount(1);
  await expect(page.getByRole("listitem")).toHaveCount(3);
  await expect(page.getByRole("button", { name: "Open receipt" })).toBeVisible();
}
