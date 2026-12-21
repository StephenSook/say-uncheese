import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { expectResult, stamp, startCards, takeBack } from "./workshop";

async function scan(page: Page, screen: string) {
  await test.step(screen, async () => {
    await page.evaluate(() => document.fonts.ready);
    const controls = page.locator([
      "a[href]", "button", "input", "select", "textarea", "summary", "canvas",
      "[tabindex]:not([tabindex='-1'])", "[contenteditable=true]", "[onclick]",
      "[role=button]", "[role=link]", "[role=checkbox]", "[role=switch]", "[role=tab]",
    ].join(",")).filter({ visible: true });
    const small = await controls.evaluateAll(nodes => nodes.flatMap(node => {
      // Inert content cannot take focus or clicks, so it is not a target.
      if (node.closest("[inert]")) return [];
      const { width, height } = node.getBoundingClientRect();
      return width >= 44 && height >= 44 ? [] : [{ target: node.outerHTML.slice(0, 150), width, height }];
    }));
    expect.soft(small, screen + " targets below 44 CSS pixels").toEqual([]);
    // WCAG 2.1 A and AA, the level we hold the product to. axe best-practice and
    // experimental rules are advice, not conformance, so they are left out.
    const { violations } = await new AxeBuilder({ page })
      .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
    expect.soft(violations.map(({ id, nodes }) => ({
      id, nodes: nodes.map(({ target, failureSummary }) => ({ target, failureSummary })),
    })), screen).toEqual([]);
  });
}

for (const viewport of [{ width: 390, height: 844 }, { width: 1440, height: 900 }]) {
  test.describe("accessibility at " + viewport.width, () => {
    test.use({ viewport, hasTouch: viewport.width === 390 });

    test("landing with the intro", async ({ page }) => {
      await page.emulateMedia({ reducedMotion: "no-preference" });
      await page.goto("/");
      await expect(page.locator(".skip-dive")).toBeVisible();
      await scan(page, "landing");
    });

    test("landing, loading error and drawing", async ({ page }) => {
      await page.emulateMedia({ reducedMotion: "no-preference" });
      // Keep the loader in view by failing the intro's font fetch, not the page's fonts.
      await page.route(/\.woff2(\?|$)/, route => route.request().resourceType() === "fetch"
        ? route.abort() : route.continue());
      await page.goto("/");
      await expect(page.getByRole("button", { name: "Try again" })).toBeVisible();
      await scan(page, "landing with retry");
      await page.getByRole("button", { name: "Skip" }).click();
      await expect(page.locator(".workshop-intro")).toHaveCount(0);
      await expect(page.getByLabel("Draw your face")).toBeVisible();
      await scan(page, "drawing");
    });

    test("visit, including the failed rebuild", async ({ page, context }) => {
      let resume!: () => void;
      const pending = new Promise<void>(resolve => { resume = resolve; });
      await page.route("**/v1/workshops", async route => {
        await pending;
        await route.continue();
      });
      await startCards(page);
      try {
        await expect(page.getByText("Making cards...", { exact: true })).toBeVisible();
        await scan(page, "waiting");
      } finally {
        resume();
      }
      const allow = page.getByRole("button", { name: "Allow", exact: true });
      await expect(allow).toHaveCount(3);
      await scan(page, "approval requests");
      for (const photos of [2, 3, 5]) {
        await allow.first().click();
        await expect(stamp(page, "Has your photo")).toHaveCount(photos);
      }
      await scan(page, "take-back");
      await page.getByRole("button", { name: "Hold to take it back" }).click();
      await expect(page.getByRole("button", { name: "Confirm" })).toBeVisible();
      await scan(page, "confirm");
      await page.keyboard.press("Escape");
      await takeBack(page);
      await context.setOffline(true);
      try {
        await page.waitForFunction(() => !navigator.onLine);
        await expect(page.getByText("Open receipt")).toHaveCount(0);
        await scan(page, "offline during take-back");
      } finally {
        await context.setOffline(false);
      }
      await expectResult(page);
      await scan(page, "result with failed rebuild");
      await page.getByRole("button", { name: "Open receipt" }).click();
      await expect(page.getByRole("link", { name: "Open card 1" })).toBeVisible();
      await scan(page, "receipt");
    });

    test("failed card and stalled updates", async ({ page }) => {
      let failed = false;
      await page.route(url => url.pathname.endsWith("/events"), async route => {
        if (failed) return route.fulfill({ status: 503 });
        // Fetch just the queue. Waiting for the live stream to close would hide the stall.
        const url = new URL(route.request().url());
        url.searchParams.set("wait", "0");
        const response = await route.fetch({ url: url.href });
        expect(response.ok()).toBe(true);
        const body = await response.text();
        if (!body.includes('"c3"')) return route.fulfill({ response, body });
        const last = JSON.parse(body.trim().split("\n").at(-1)!);
        failed = true;
        const event = { seq: last.seq + 1, name: "card.failed", time: new Date().toISOString(),
          data: { card: "c3", helper: "helper-3" } };
        await route.fulfill({ response, body: body + JSON.stringify(event) + "\n" });
      });
      await startCards(page);
      await expect(page.locator('[data-card="c3"][data-state="not_made"]')).toBeVisible();
      await expect(page.getByText("Card updates stopped. Trying again.")).toBeVisible();
      await scan(page, "failed card and stalled updates");
    });

    test("offline, expired and retry", async ({ page }) => {
      for (const status of [0, 500, 401]) {
        await page.route("**/v1/workshops", route => status ? route.fulfill({ status, json: {} }) : route.abort(),
          { times: 1 });
        await startCards(page);
        const message = status === 401 ? "Session expired" : status ? "Try again" : "Check your connection";
        await expect(page.getByRole("alert")).toHaveText(message);
        await scan(page, message);
      }
    });

    test("judge", async ({ page }) => {
      await page.goto("/judge");
      await expect(page.getByRole("heading", { name: "The proof" })).toBeVisible();
      await scan(page, "judge");
    });
  });
}
