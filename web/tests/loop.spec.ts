import { expect, test } from "@playwright/test";
import { expectResult, makeCards, takeBack } from "./workshop";

test("draw, approve each helper, take back and open the released card", async ({ page, context }) => {
  await makeCards(page);
  await takeBack(page);
  await expectResult(page);
  await page.getByRole("button", { name: "Open receipt" }).click();
  const ledger = page.locator(".card-receipt dl");
  for (const [label, value] of [
    ["Rebuilt clean", "1"], ["Not rebuilt", "1"], ["Released after take-back", "0"], ["Already sent", "1"],
  ] as const) {
    await expect(ledger.locator("div").filter({ has: page.getByText(label, { exact: true }) }).locator("dd")).toHaveText(value);
  }
  await expect(page.locator('section [role="alert"]')).toHaveCount(0);
  await expect(page.getByRole("link")).toHaveCount(1);
  const popup = context.waitForEvent("page");
  await page.getByRole("link", { name: "Open card 1" }).click();
  const card = await popup;
  await expect(card.locator("img")).toHaveJSProperty("naturalWidth", 16);
  await card.close();
});
