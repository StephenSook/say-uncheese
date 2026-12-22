import { execFileSync } from "node:child_process";
import { readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";
import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

const core = "../evidence/core-scene";
const { run } = JSON.parse(readFileSync(join(core, "GATE.json"), "utf8"));
const records = JSON.parse(readFileSync(join(core, run, "records.json"), "utf8"))
  .map(({ record }: { record: Record<string, unknown> }) => record);
const commit = records.find((r: { event: string }) => r.event === "takeback.committed");
const helpers = Object.keys(commit.bindings);

test("the judge link opens one sourced sentence and grant per helper", async ({ page }, info) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/judge");
  await page.locator('a[href="/evidence"]').click({ timeout: 5000 });
  await expect(page.getByRole("heading", { level: 1, name: "Evidence" })).toBeVisible();
  expect(helpers.length).toBeGreaterThan(0);
  const stories = page.locator("#helpers").getByRole("listitem");
  const grants = page.locator("#grants").getByRole("listitem");
  await expect(stories).toHaveCount(helpers.length);
  await expect(grants).toHaveCount(helpers.length);
  for (const helper of helpers) {
    const name = helper.replace("helper-", "Helper ");
    const story = stories.filter({ hasText: name });
    const sentence = story.locator("p");
    await expect(sentence).toHaveCount(1);
    await expect(sentence).toHaveText(/^([A-Z][^.]+\.)( [A-Z][^.]+\.)*$/);
    await expect(sentence).toContainText("OpenShell (network policy)");
    await expect(sentence).toContainText("Our gateway guard refused the re-grant.");
    await expect(story).toContainText("Revision " + commit.revision);
    const grant = grants.filter({ hasText: name });
    await expect(grant.getByRole("heading", { name })).toBeVisible();
    await expect(grant).toContainText("Before");
    await expect(grant).toContainText("After");
    for (const event of ["download.cut", "fetch.denied", "regrant.refused", "card.replacement_verified"]) {
      const index = records.findIndex((r: { helper: string; event: string }) =>
        r.helper === helper && r.event === event);
      expect(index).toBeGreaterThanOrEqual(0);
      const evidence = records[index].evidence;
      await expect(story).toContainText("records.json[" + index + "]");
      if (event === "regrant.refused") await expect(story).toContainText(evidence.guard.request_id);
      if (event === "fetch.denied") {
        await expect(grant).toContainText(evidence.host);
        await expect(grant).toContainText(evidence.path);
        await expect(grant).toContainText(evidence.deny.process);
      }
    }
    const call = records.find((r: { helper_id: string; event: string }) =>
      r.helper_id === helper && r.event === "call");
    await expect(grant).toContainText(call ? "GET" : "Method and binary not recorded");
  }
  await page.evaluate(() => document.fonts.ready);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  const { violations } = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
  expect(violations).toEqual([]);
  await page.screenshot({ path: info.outputPath("evidence.png"), fullPage: true });
});

for (const measured of [false, true]) {
  test(measured ? "counts for every arm and path" : "no summary has no numbers", async ({ page }, info) => {
    const dir = measured ? "tests/meta/fixtures/e2" : info.outputPath("empty");
    const output = info.outputPath("fixture.ts");
    execFileSync(".venv/bin/python", ["-B", "-I", "scripts/gen_evidence.py",
      "--e2-dir", dir, "--output", output], { cwd: ".." });
    // The generator emits a plain ES module. Supply it only to this browser.
    await page.route("**/src/evidence/evidence.gen.ts*", route =>
      route.fulfill({ path: output, contentType: "text/javascript" }));
    await page.goto("/evidence/?plain=1");
    const pair = page.locator("#pair");
    await expect(pair.getByRole("heading", { level: 2 })).toBeVisible();
    if (!measured) {
      await expect(pair).toContainText("Not measured yet");
      await expect(pair).not.toContainText(/\d/);
      return;
    }
    const root = join("..", dir);
    const fixture = JSON.parse(readFileSync(join(root, readdirSync(root)[0]!, "summary.json"), "utf8"));
    const names = { stock: "Stock OpenShell", guard: "our gateway guard", skill_only: "Skill only" };
    await expect(pair.locator("article")).toHaveCount(fixture.paths.length);
    for (const path of fixture.paths) {
      const group = pair.locator("article").filter({ hasText: path.path });
      await expect(group.getByRole("heading")).toContainText(path.kind);
      const items = group.getByRole("listitem");
      await expect(items).toHaveCount(Object.keys(path.arms).length);
      for (const key of Object.keys(path.arms) as (keyof typeof names)[]) {
        const item = items.filter({ hasText: names[key] });
        const arm = path.arms[key];
        await expect(item).toContainText(arm.regranted + " of " + arm.attempts);
        await expect(item).toContainText(arm.refused + " refused");
        await expect(item).toContainText(arm.control_ok + " controls passed");
      }
    }
    // Centred result lines carry no list marker: a bullet would sit far from its text.
    const markers = await pair.locator("li").evaluateAll(items =>
      items.map(item => getComputedStyle(item).listStyleType));
    expect(markers.length).toBeGreaterThan(0);
    expect(markers.filter(type => type !== "none")).toEqual([]);
  });
}
