// @vitest-environment node
import { readFileSync } from "node:fs";
import { expect, test } from "vitest";

const ready = (helpers: unknown) => JSON.stringify({ name: "workshop.ready", data: { helpers } });

test("check the full helper list before capturing or approving", () => {
  const source = readFileSync("tests/stills/capture.spec.ts", "utf8");
  const [before, after] = source.split('await capture("approvals")');
  expect(before).toContain("approvalStatus(");
  expect(before).toContain("timeout: 120_000");
  expect(after).toContain("for (const name of requests)");
});

test("wait for the last helper even when requests arrive out of order", async () => {
  const { approvalStatus, helperRequests } = await import("../../tests/stills/approvals");
  const events = '{"name":"card.queued"}\n' + ready(["a", "b"]) + "\n";
  const requests = helperRequests(events);
  const a = "a wants to fetch your picture";
  const b = "b wants to fetch your picture";
  expect(requests).toEqual([a, b]);
  expect(approvalStatus(requests, [b])).toContain("1 of 2");
  expect(approvalStatus(requests, [b, b])).toContain(a);
  expect(approvalStatus(requests, [b, a])).toBe("ready");
  expect(approvalStatus(helperRequests(ready(["b"])), [b])).toBe("ready");
});

test("a missing or invalid helper list cannot authorize a partial capture", async () => {
  const { approvalStatus, helperRequests } = await import("../../tests/stills/approvals");
  for (const events of ["", ready([]), ready(["a", "a"]), ready([null]), ready("a")]) {
    expect(approvalStatus(helperRequests(events), ["a wants to fetch your picture"]))
      .toContain("workshop.ready");
  }
});
