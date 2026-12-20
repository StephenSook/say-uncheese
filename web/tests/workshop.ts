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
  await expect(page.getByRole("group")).toHaveCount(3);
  await expect(stamp(page, "Has your photo")).toHaveCount(0);
  for (const n of [1, 2, 3]) {
    const prompt = page.getByRole("group", { name: "helper-" + n + " wants to fetch your picture" });
    const allow = prompt.getByRole("button", { name: "Allow", exact: true });
    if (n === 1) await expect(allow).toBeFocused();
    const approved = page.waitForResponse(r =>
      r.url().endsWith("/approve") && r.request().method() === "POST");
    await allow.click();
    expect(await (await approved).json()).toEqual({ approved: true });
    await expect(prompt).toHaveCount(0);
    // The second download is still open when the visitor takes the picture back.
    await expect(stamp(page, "Has your photo")).toHaveCount(n === 3 ? 2 : 1);
  }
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
  await expect(stamp(page, "Rebuilt")).toHaveCount(1);
  await expect(stamp(page, "Not rebuilt yet")).toHaveCount(1);
  await expect(stamp(page, "Has your photo")).toHaveCount(1);
  await expect(page.getByRole("listitem")).toHaveCount(3);
  await expect(page.getByRole("button", { name: "Open receipt" })).toBeVisible();
  await expect(page.locator('[data-card="c1"] span')).toHaveCount(1);
  await expect(page.locator('[data-card="c4"]')).toContainText("Stopped by OpenShell");
  await expect(page.locator('[data-card="c3"]')).toContainText("Refused");
  await expect(page.locator('[data-card="c3"]')).toContainText("Not rebuilt yet");
}
