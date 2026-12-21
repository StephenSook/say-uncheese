import { expect, test, type Page } from "@playwright/test";
import { makeCards, takeBack } from "./workshop";

const label = "Check this card";

async function rebuilt(page: Page) {
  await makeCards(page);
  await expect(page.getByRole("button", { name: label })).toHaveCount(0);
  await takeBack(page);
  await expect(page.getByRole("button", { name: "Open receipt" })).toBeVisible();
  await expect(page.getByRole("button", { name: label })).toHaveCount(4);
  return page.locator('[data-card="c9"]');
}

test("the card exactly as the server sent it passes", async ({ page }) => {
  const tile = await rebuilt(page);
  await tile.getByRole("button", { name: label }).click();
  await expect(tile.getByRole("status")).toHaveText("Pass");
});

for (const tamper of [false, true]) {
  test(tamper ? "one changed pixel differs" : "the same pixels saved again differ", async ({ page }) => {
    let loads = 0, downloads = 0;
    page.on("request", r => { if (r.url().endsWith(".wasm")) loads++; });
    await page.route("**/cards/c9", async route => {
      downloads++;
      const response = await route.fetch();
      expect(response.ok()).toBe(true);
      const original = await response.body();
      const png = await page.evaluate(async ({ data, tamper }) => {
        const image = new Image();
        image.src = "data:image/png;base64," + data;
        await image.decode();
        const canvas = document.createElement("canvas");
        canvas.width = image.width;
        canvas.height = image.height;
        const ctx = canvas.getContext("2d")!;
        ctx.drawImage(image, 0, 0);
        if (tamper) {
          const pixel = ctx.getImageData(image.width - 1, image.height - 1, 1, 1);
          pixel.data[0] = pixel.data[0]! ^ 1;
          ctx.putImageData(pixel, image.width - 1, image.height - 1);
        }
        return canvas.toDataURL().split(",")[1]!;
      }, { data: original.toString("base64"), tamper });
      const body = Buffer.from(png, "base64");
      expect(body.equals(original)).toBe(false);
      await route.fulfill({ response, body });
    });
    const tile = await rebuilt(page);
    await expect(tile.locator(".card-face a img")).toBeVisible();
    expect(loads).toBe(0);
    await tile.getByRole("button", { name: label }).click();
    const stamp = tile.getByRole("status");
    // Only the exact file the server made passes. A re-saved copy has room for more than the card.
    await expect(stamp).toHaveText("Differs");
    await expect(stamp.locator("svg path")).toHaveCount(2);
    expect(loads).toBe(1);
    expect(downloads).toBe(1);
  });
}

for (const fault of ["recipe", "wasm", "png"]) {
  test("could not check missing or broken " + fault, async ({ page }) => {
    if (fault === "recipe") await page.route("**/receipt", async route => {
      const response = await route.fetch();
      const json = await response.json();
      if (json.clean_recipes) delete json.clean_recipes.c9;
      await route.fulfill({ response, json });
    });
    if (fault === "wasm") await page.route("**/*.wasm", route => route.abort());
    if (fault === "png") await page.route("**/cards/c9", route =>
      route.fulfill({ contentType: "image/png", body: "broken" }));
    const tile = await rebuilt(page);
    await tile.getByRole("button", { name: label }).click();
    await expect(tile.getByRole("status")).toHaveText("Could not check");
  });
}
