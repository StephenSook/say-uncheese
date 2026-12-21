import { expect, test } from "@playwright/test";
import { expectResult, makeCards, stamp, takeBack } from "./workshop";

declare global {
  interface Window {
    audit: { seq: number; added: string[]; early: string[] };
  }
}

test("replay exactly the missing effects after two seconds offline", async ({ page, context }) => {
  // Watch the actual NDJSON bytes before the app reads them, including replay.
  await page.addInitScript(() => {
    const audit = window.audit = { seq: 0, added: [] as string[], early: [] as string[] };
    const allowed = new Map<string, number>();
    const labels: Record<string, string> = {
      "card.made": "Has your photo", "download.cut": "Stopped by OpenShell",
      "regrant.refused": "Refused", "card.rebuilt": "Rebuilt",
      "card.not_rebuilt": "Not rebuilt yet", "card.failed": "Not made",
    };
    const fetch = window.fetch.bind(window);
    window.fetch = async (...args) => {
      const response = await fetch(...args);
      if (!response.body || !response.headers.get("content-type")?.includes("ndjson")) return response;
      const decoder = new TextDecoder();
      let pending = "";
      const stream = response.body.pipeThrough(new TransformStream({
        transform(chunk, controller) {
          const lines = (pending + decoder.decode(chunk, { stream: true })).split("\n");
          pending = lines.pop()!;
          for (const line of lines) {
            const event = JSON.parse(line);
            if (event.seq <= audit.seq) continue;
            audit.seq = event.seq;
            const label = labels[event.name];
            // A refusal covers both cards of its helper. The first card already went to the recipient.
            const cards = event.name === "regrant.refused" && event.data.helper !== "helper-1" ? 2 : 1;
            if (label) allowed.set(label, (allowed.get(label) ?? 0) + cards);
          }
          controller.enqueue(chunk);
        },
      }));
      return new Response(stream, { headers: response.headers });
    };
    new MutationObserver(records => {
      for (const record of records) {
        for (const node of record.addedNodes) {
          if (!(node instanceof HTMLElement) || !node.dataset.stamp) continue;
          const label = node.dataset.stamp;
          audit.added.push(label);
          const count = allowed.get(label) ?? 0;
          if (!count) audit.early.push(label);
          allowed.set(label, count - 1);
        }
      }
    }).observe(document, { subtree: true, childList: true });
  });
  await makeCards(page);
  await takeBack(page);
  await context.setOffline(true);
  let after: number;
  try {
    await page.waitForFunction(() => !navigator.onLine);
    after = await page.evaluate(() => window.audit.seq);
    await page.waitForTimeout(2000);
    await expect(stamp(page, "Rebuilt")).toHaveCount(0);
    await expect(stamp(page, "Not rebuilt yet")).toHaveCount(0);
    await expect(page.getByText("Open receipt")).toHaveCount(0);
  } finally {
    await context.setOffline(false);
  }
  await expectResult(page);
  await expect(page.getByRole("group")).toHaveCount(0);
  const audit = await page.evaluate(() => window.audit);
  expect(audit.seq).toBeGreaterThan(after);
  expect(audit.early).toEqual([]);
  expect(audit.added).toEqual([
    ...Array(5).fill("Has your photo"), "Not made",
    "Refused", "Stopped by OpenShell", ...Array(4).fill("Refused"), ...Array(4).fill("Rebuilt"), "Not rebuilt yet",
  ]);
});
