import { expect, type Page } from "@playwright/test";

export function stamp(page: Page, text: string) {
  return page.locator('[data-stamp="' + text + '"]');
}

export async function startCards(page: Page) {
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
}

export async function makeCards(page: Page) {
  await startCards(page);
  await expect(page.getByRole("group")).toHaveCount(3);
  await expect(stamp(page, "Has your photo")).toHaveCount(0);
  // Each helper makes two cards. The second helper's last download stays open.
  for (const [n, photos] of [[1, 2], [2, 3], [3, 5]] as const) {
    const prompt = page.getByRole("group", { name: "helper-" + n + " wants to fetch your picture" });
    const allow = prompt.getByRole("button", { name: "Allow", exact: true });
    if (n === 1) await expect(allow).toBeFocused();
    const approved = page.waitForResponse(r =>
      r.url().endsWith("/approve") && r.request().method() === "POST");
    await allow.click();
    expect(await (await approved).json()).toEqual({ approved: true });
    await expect(prompt).toHaveCount(0);
    await expect(stamp(page, "Has your photo")).toHaveCount(photos);
  }
  await expect(page.getByRole("listitem")).toHaveCount(8);
  await expect(page.locator('[data-card="c4"]')).toContainText("Queued");
  for (const [card, name] of [["c7", "Envelope"], ["c8", "Tag"]] as const) {
    await expect(page.locator('[data-card="' + card + '"]')).toHaveText(name);
  }
}

/** Only a released card has its real picture. The others are drawings. */
export async function expectPictures(page: Page, cards: string[]) {
  await expect(page.locator(".card-wall li:has(.card-face img)")).toHaveCount(cards.length);
  for (const card of cards) {
    const image = page.locator(`[data-card="${card}"] .card-face img`);
    await expect(image).not.toHaveJSProperty("naturalWidth", 0);
    // The whole card is inside its frame, in its own shape.
    expect(await image.evaluate((node: HTMLImageElement) => {
      const card = node.getBoundingClientRect(), face = node.closest(".card-face")!.getBoundingClientRect();
      const inside = card.top > face.top && card.left > face.left && card.bottom < face.bottom && card.right < face.right;
      return inside && Math.abs(card.width / card.height - node.naturalWidth / node.naturalHeight) < .03;
    }), card).toBe(true);
  }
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
  await expect(stamp(page, "Rebuilt")).toHaveCount(4);
  await expect(stamp(page, "Not rebuilt yet")).toHaveCount(1);
  await expect(stamp(page, "Has your photo")).toHaveCount(1);
  await expect(page.getByRole("listitem")).toHaveCount(8);
  await expect(page.getByRole("button", { name: "Open receipt" })).toBeVisible();
  await expect(stamp(page, "Refused")).toHaveCount(0);
  await expect(page.locator('.card-wall [data-verdict="denied"], .card-wall [data-verdict="none_open"]')).toHaveCount(0);
  await expect(page.locator('[data-card="c1"] [data-stamp]')).toHaveCount(1);
  // The stopped download belongs to card 4, which is now its replacement.
  await expect(page.locator('[data-card="c11"]')).toContainText("Stopped by OpenShell");
  await expect(page.locator('[data-card="c6"]')).toContainText("Not rebuilt yet");
}
