import { expect, test } from "@playwright/test";
import { expectResult, makeCards, takeBack } from "./workshop";

test("draw, approve each helper, take back and open the released card", async ({ page, context }) => {
  await makeCards(page);
  await takeBack(page);
  await expectResult(page);
  await page.getByRole("button", { name: "Open receipt" }).click();
  await expect(page.getByText("rebuilt 1", { exact: true })).toBeVisible();
  await expect(page.getByText("failed 1", { exact: true })).toBeVisible();
  await expect(page.getByText("sent after take-back (demo) 0", { exact: true })).toBeVisible();
  await expect(page.locator('section [role="alert"]')).toHaveCount(0);
  await expect(page.getByText("already sent (demo) 1", { exact: true })).toBeVisible();
  await expect(page.getByRole("link")).toHaveCount(1);
  const popup = context.waitForEvent("page");
  await page.getByRole("link", { name: "Open card 1" }).click();
  const card = await popup;
  await expect(card.locator("img")).toHaveJSProperty("naturalWidth", 16);
  await card.close();
});
