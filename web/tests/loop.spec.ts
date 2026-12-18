import { expect, test } from "@playwright/test";
import { expectResult, makeCards, takeBack } from "./workshop";

test("draw, make cards, take the drawing back and open a released card", async ({ page }) => {
  await makeCards(page);
  await takeBack(page);
  await expectResult(page);
  await page.getByRole("button", { name: "Open receipt" }).click();
  await expect(page.getByText("rebuilt 2", { exact: true })).toBeVisible();
  await expect(page.getByText("already sent 1", { exact: true })).toBeVisible();
  await expect(page.getByRole("link")).toHaveCount(3);
  const popup = page.waitForEvent("popup");
  await page.getByRole("link", { name: "Open card 1" }).click();
  const card = await popup;
  await expect(card.locator("img")).toHaveJSProperty("naturalWidth", 16);
  await card.close();
});
