import { createHash } from "node:crypto";
import { writeFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Locator, type Response } from "@playwright/test";
import { stamp, takeBack } from "../workshop";
import { approvalStatus, helperRequests } from "./approvals";

test("capture the deployed build", async ({ page }) => {
  const origin = process.env.STILLS_ORIGIN!;
  const out = process.env.STILLS_OUT!;
  const visit = process.env.STILLS_VISIT === "1";
  const screens: { screen: string; width: number; file: string; sha256: string }[] = [];
  const cdp = await page.context().newCDPSession(page);
  let build = "";

  async function capture(screen: string, anchor?: Locator) {
    expect(new URL(page.url()).origin).toBe(origin);
    const mark = await page.locator('meta[name="say-uncheese-build"]').getAttribute("content");
    if (!mark?.trim()) throw new Error("Missing build mark");
    if (!build) build = mark;
    expect(mark).toBe(build);
    // Resize the same tab so the phone and desktop show the very same visit.
    for (const [width, height, scale] of [[390, 844, 3], [1440, 900, 1]] as const) {
      const mobile = width === 390;
      await page.setViewportSize({ width, height });
      await cdp.send("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: scale, mobile });
      await cdp.send("Emulation.setTouchEmulationEnabled", { enabled: mobile });
      await page.evaluate(async () => {
        await document.fonts.ready;
        await Promise.all([...document.images].map(image => image.decode()));
        // The page keeps changing height for a moment after a resize (measured: 5146 px
        // right after desktop to phone, 4393 px about 400 ms later). Scroll only once the
        // height has held still for three readings 100 ms apart, or a scroll lands short.
        let last = -1;
        for (let still = 0, tries = 0; still < 3; tries++) {
          if (tries === 50) throw new Error("The page height never settled after the resize");
          await new Promise(resolve => setTimeout(resolve, 100));
          const height = document.scrollingElement!.scrollHeight;
          still = height === last ? still + 1 : 0;
          last = height;
        }
        scrollTo(0, 0);
      });
      if (anchor) {
        await anchor.evaluate(el => el.scrollIntoView({ block: "center" }));
        // The whole anchor must show in the still, not a sliver of it.
        await expect(anchor).toBeInViewport({ ratio: 1 });
      }
      await page.evaluate(() => new Promise<void>(resolve =>
        requestAnimationFrame(() => requestAnimationFrame(() => resolve()))));
      const file = screen + "-" + width + ".png";
      // Capture through the same CDP session that set the pixel ratio. page.screenshot
      // applies Playwright's own context metrics (ratio 1), so the phone still came out
      // at 390 x 844 instead of 1170 x 2532.
      const { data } = await cdp.send("Page.captureScreenshot", { format: "png", fromSurface: true });
      const png = Buffer.from(data, "base64");
      writeFileSync(join(out, file), png);
      expect([png.readUInt32BE(16), png.readUInt32BE(20)]).toEqual([width * scale, height * scale]);
      screens.push({ screen, width, file, sha256: createHash("sha256").update(png).digest("hex") });
    }
  }

  await page.goto(origin + "/judge");
  await expect(page.getByRole("heading", { name: "The proof" })).toBeVisible();
  await capture("judge");
  // Each proof section links out to its raw record. Stay on the judged origin.
  for (const [name, title] of [
    ["stopped", "The photo stopped"], ["blocked", "It stays blocked"], ["cards", "The cards came back"],
  ] as const) {
    const link = page.getByRole("link", { name: "Raw record, " + title, exact: true });
    await expect(link).toBeVisible();
    await capture(name, link);
  }

  await page.goto(origin + "/");
  const canvas = page.getByLabel("Draw your face");
  await expect(canvas).toBeVisible();
  await capture("landing");
  if (visit) {
    await canvas.scrollIntoViewIfNeeded();
    const box = await canvas.boundingBox();
    if (!box) throw new Error("Missing drawing pad");
    for (const [x, y, dx, dy] of [[.32, .32, 0, .08], [.68, .32, 0, .08],
      [.28, .62, .22, .12], [.5, .74, .22, -.12]] as const) {
      await page.mouse.move(box.x + x * box.width, box.y + y * box.height);
      await page.mouse.down();
      await page.mouse.move(box.x + (x + dx) * box.width, box.y + (y + dy) * box.height, { steps: 8 });
      await page.mouse.up();
    }
    await capture("drawing", canvas);
    // Pause the request while photographing the transient wait screen. Never replace its reply.
    let resume!: () => void;
    const pending = new Promise<void>(resolve => { resume = resolve; });
    await page.route("**/v1/workshops", async route => {
      await pending;
      await route.continue();
    });
    // Observe the page's own event stream before the workshop can start.
    let requests: string[] = [];
    async function readHelpers(response: Response) {
      if (!response.ok() || response.request().method() !== "GET" ||
          !/^\/v1\/workshops\/[^/]+\/events$/.test(new URL(response.url()).pathname)) return;
      const helpers = helperRequests(await response.text().catch(() => ""));
      if (helpers.length) requests = helpers;
    }
    page.on("response", readHelpers);
    try {
      await page.getByRole("button", { name: "Make cards" }).click();
      await expect(page.getByText("Making cards...", { exact: true })).toBeVisible();
      await capture("waiting");
    } finally {
      resume();
    }
    const allow = page.getByRole("button", { name: "Allow", exact: true });
    const prompts = page.getByRole("group").filter({ has: allow });
    await expect.poll(async () => {
      const visible = await prompts.evaluateAll(groups => groups.map(g => g.getAttribute("aria-label")));
      return approvalStatus(requests, visible);
    }, { timeout: 120_000, message: "Waiting for every workshop helper to ask for approval" }).toBe("ready");
    page.off("response", readHelpers);
    await capture("approvals");
    for (const name of requests) {
      const group = page.getByRole("group", { name, exact: true });
      const reply = page.waitForResponse(r => r.url().endsWith("/approve") && r.request().method() === "POST");
      await group.getByRole("button", { name: "Allow", exact: true }).click();
      expect((await reply).ok()).toBe(true);
      await expect(group).toHaveCount(0);
    }
    await expect(stamp(page, "Has your photo").first()).toBeVisible({ timeout: 90_000 });
    await capture("take-back");
    await takeBack(page);
    const open = page.getByRole("button", { name: "Open receipt" });
    await expect(open).toBeVisible({ timeout: 90_000 });
    await capture("result");
    await open.click();
    await expect(page.locator(".card-receipt dl")).toBeVisible();
    await capture("receipt");
  }
  writeFileSync(join(out, "index.json"), JSON.stringify({ origin, build, visit, screens }, null, 2) + "\n");
});
