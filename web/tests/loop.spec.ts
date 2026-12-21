import { expect, test } from "@playwright/test";
import { expectPictures, expectResult, makeCards, startCards, takeBack } from "./workshop";

test("draw, approve each helper, take back and open the released card", async ({ page, context }) => {
  await makeCards(page);
  await expectPictures(page, ["c1", "c7", "c8"]);
  await takeBack(page);
  await expectResult(page);
  // Four cards came back. The card that failed stays a drawing.
  await expectPictures(page, ["c1", "c9", "c10", "c11", "c12", "c7", "c8"]);
  await page.getByRole("button", { name: "Open receipt" }).click();
  const ledger = page.locator(".card-receipt dl");
  for (const [label, value] of [
    ["Rebuilt clean", "4"], ["Not rebuilt", "1"], ["Released after take-back (demo)", "0"], ["Already sent (demo)", "1"],
    ["Other items unchanged", "2"],
  ] as const) {
    await expect(ledger.locator("div").filter({ has: page.getByText(label, { exact: true }) }).locator("dd")).toHaveText(value);
  }
  await expect(page.locator(".card-receipt li")).toHaveText([
    /Card 1.*Sent/, /Card 2.*Rebuilt/, /Card 3.*Rebuilt/, /Card 4.*Rebuilt/, /Card 5.*Rebuilt/, /Card 6.*Not rebuilt yet/,
    /Envelope.*Unchanged/, /Tag.*Unchanged/,
  ]);
  await expect(page.locator('section [role="alert"]')).toHaveCount(0);
  const checks = page.locator(".receipt-checks");
  await expect(checks.getByRole("heading", { name: "Checks" })).toBeVisible();
  await expect(checks.locator("strong")).toHaveText(["Open download", "New request", "Access again"]);
  await expect(checks.locator("[data-stamp=cut]")).toHaveText("Stopped by OpenShell");
  for (const [word, count] of [["Nothing open", 2], ["Blocked", 3], ["Refused", 3]] as const) {
    await expect(checks.getByRole("img", { name: word + ", " + count + " helpers" })).toContainText("x" + count);
  }
  await page.reload();
  await expect(checks.getByRole("img", { name: "Blocked, 3 helpers" })).toBeVisible();
  await expect(page.getByRole("link")).toHaveCount(1);
  const popup = context.waitForEvent("page");
  await page.getByRole("link", { name: "Open card 1" }).click();
  const card = await popup;
  await expect(card.locator("img")).toHaveJSProperty("naturalWidth", 1500);
  await card.close();
});

test("keep a failed card visible while updates stall and recover", async ({ page }) => {
  let misses = 0;
  await page.route(url => url.pathname.endsWith("/events"), async route => {
    const url = new URL(route.request().url());
    if (url.searchParams.get("after") === "0") {
      // Read the scripted API's queue without waiting for more approvals.
      url.searchParams.set("wait", "0");
      // The page starts reading before its grant has queued anything. Read again until it has.
      let response = await route.fetch({ url: url.href });
      let backlog = await response.text();
      for (let tries = 0; response.ok() && !backlog.trim() && tries < 50; tries++) {
        await new Promise(resolve => setTimeout(resolve, 100));
        response = await route.fetch({ url: url.href });
        backlog = await response.text();
      }
      expect(response.ok()).toBe(true);
      const last = JSON.parse(backlog.trim().split("\n").at(-1)!);
      const failure = {
        seq: last.seq + 1, name: "card.failed", time: new Date().toISOString(),
        data: { card: "c3", helper: "helper-3" },
      };
      await route.fulfill({ response, body: backlog + JSON.stringify(failure) + "\n" });
    } else if (misses < 3) {
      misses++;
      await route.fulfill({ status: 503 });
    } else {
      await route.fulfill({ status: 200, contentType: "application/x-ndjson", body: "" });
    }
  });
  await startCards(page);
  const failed = page.locator('.card-wall [data-card="c3"][data-state="not_made"]');
  await expect(failed.getByText("Not made", { exact: true })).toBeVisible();
  await expect(failed.locator(".sticker,.peeling,.rebuild-cover")).toHaveCount(0);
  const status = page.locator('.workshop > [role="status"]');
  await expect(status).toHaveText("Card updates stopped. Trying again.");
  expect(misses).toBe(3);
  await expect(status).toBeVisible();
  await expect(status).toBeEmpty();
  await expect(failed.getByText("Not made", { exact: true })).toBeVisible();
});
