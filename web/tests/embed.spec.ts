import { expect, test, type Page } from "@playwright/test";
import { build } from "vite";
import { expectPictures, expectResult, makeCards, takeBack } from "./workshop";

const host = "http://localhost:5179/tests/embed-host.html";
const app = "http://127.0.0.1:5179/?intro=0#draw";

// The workshop helpers navigate the host and use its mouse, but look inside the frame.
function workshop(page: Page) {
  const frame = page.frameLocator("iframe");
  const visit: Pick<Page, "goto" | "mouse" | "waitForResponse" | "getByLabel" | "getByRole" | "locator"> = {
    goto: () => page.goto(host),
    mouse: page.mouse,
    waitForResponse: page.waitForResponse.bind(page),
    getByLabel: frame.getByLabel.bind(frame),
    getByRole: frame.getByRole.bind(frame),
    locator: frame.locator.bind(frame),
  };
  return visit as Page;
}

test("a cross-origin visit resumes the take-back and the receipt after host reloads", async ({ page }) => {
  const visit = workshop(page);
  await makeCards(visit);
  expect(new URL(page.url()).origin).not.toBe(new URL(app).origin);
  await expectPictures(visit, ["c1", "c7", "c8"]);
  await takeBack(visit);
  await page.reload();
  await expectResult(visit);
  await visit.getByRole("button", { name: "Open receipt" }).click();
  const checks = visit.getByRole("img", { name: "Blocked, 3 helpers" });
  await expect(checks).toBeVisible();
  await page.reload();
  await expect(checks).toBeVisible();
  await expect(visit.getByRole("link", { name: "Open card 1" })).toBeVisible();
  await expect(visit.getByRole("link", { name: "Open full page" })).toBeVisible();
});

test("only the framed header links to the full address in a new tab", async ({ page }) => {
  await page.goto(host);
  const frame = page.frameLocator("iframe");
  const link = frame.locator("header").getByRole("link");
  await expect(link).toBeVisible();
  await expect(link).toHaveText("Open full page");
  await expect(link).toHaveAttribute("href", app);
  await expect(link).toHaveAttribute("target", "_blank");
  await expect(link).toHaveAttribute("rel", "noopener");
  const popup = page.context().waitForEvent("page");
  await link.click();
  const full = await popup;
  await expect(full).toHaveURL(app);
  await expect(full.getByLabel("Draw your face")).toBeVisible();
  await expect(full.getByRole("link", { name: "Open full page" })).toHaveCount(0);
  await full.close();
});

test("a sandbox can show the drawing and report a failed start without storage", async ({ page }) => {
  const errors: Error[] = [];
  page.on("pageerror", error => errors.push(error));
  // The sandbox has an opaque origin. Serve the built modules with CORS, without Vite's dev client.
  const result = await build({ configLoader: "runner", logLevel: "error", build: { write: false } });
  if (!("output" in result)) throw new Error("Expected a single web build");
  const types: Record<string, string> = {
    html: "text/html", css: "text/css", js: "text/javascript", woff2: "font/woff2",
  };
  await page.route(new URL(app).origin + "/**", route => {
    const path = new URL(route.request().url()).pathname;
    if (path.startsWith("/v1/")) return route.abort();
    const name = path === "/" ? "index.html" : path.slice(1);
    const file = result.output.find(item => item.fileName === name);
    if (!file) return route.continue();
    return route.fulfill({
      body: Buffer.from(file.type === "chunk" ? file.code : file.source),
      contentType: types[name.split(".").pop()!],
      headers: { "Access-Control-Allow-Origin": "*" },
    });
  });
  await page.goto(host + "?sandbox");
  const frame = page.frameLocator("iframe");
  const canvas = frame.getByLabel("Draw your face");
  await expect(canvas).toBeVisible();
  expect(await canvas.evaluate(() => {
    try { return !!window.sessionStorage; } catch { return false; }
  })).toBe(false);
  const link = frame.getByRole("link", { name: "Open full page" });
  await expect(link).toBeVisible();
  await expect(link).toHaveAttribute("href", app);
  await frame.getByRole("button", { name: "Make cards" }).click();
  await expect(frame.getByRole("alert")).toHaveText(/^(Check your connection|Try again)$/);
  await expect(link).toBeVisible();
  expect(errors).toEqual([]);
});
