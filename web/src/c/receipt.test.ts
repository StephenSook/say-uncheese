import { expect, test, vi } from "vitest";
import { durations } from "../base/tokens.gen";
import { Api } from "../api/client";
import { wallState } from "./card-wall";
import { createReceipt, createTakebackWall } from "./receipt";
import { event, media } from "./test-support";

const base = {
  N: 12, K: 6, F: 3, pending: 1, unverified: 2, failed: 3, rows: [],
  cards: [
    { card: "c1", state: "released" }, { card: "c2", state: "rebuilt" },
    { card: "c3", state: "not_rebuilt" }, { card_id: "c4", state: "pending" },
  ],
  takeback: "incomplete", state: "complete",
};

function checks(...facts: [string, Parameters<typeof event>[0]][]) {
  return wallState([event("takeback.committed", {}),
    ...facts.map(([helper, name], i) => event(name, { helper }, i + 2))]).helpers;
}

test("count each helper once per check and keep unchecked results in their own rows", () => {
  media(true);
  const root = document.createElement("div");
  const helpers = checks(
    ["c", "fetch.denied"], ["b", "fetch.denied"], ["a", "fetch.denied"], ["c", "fetch.denied"],
    ["a", "download.cut"], ["b", "download.not_cut"], ["c", "download.none_open"],
    ["d", "fetch.not_denied"], ["e", "fetch.could_not_check"],
    ["b", "regrant.refused"], ["c", "regrant.allowed"], ["e", "regrant.could_not_check"],
  );
  const view = createReceipt(root, base, { helpers });
  try {
    const block = root.querySelector("small + section")!;
    expect(block?.querySelector("h3")?.textContent).toBe("Checks");
    expect(block.nextElementSibling?.tagName).toBe("UL");
    const rows = [...block.querySelectorAll(":scope > div")];
    expect(rows.map(row => row.firstChild?.textContent)).toEqual(["Open download", "New request", "Access again"]);
    expect(rows.map(row => [...row.querySelectorAll("[data-stamp]")].map(s => s.textContent))).toEqual([
      ["Stopped by OpenShell", "Not stopped", "Nothing open"],
      ["Blocked", "Not blocked", "Not checked"],
      ["Refused", "Let back in", "Not checked"],
    ]);
    const counted = block.querySelector('[role="img"][aria-label="Blocked, 3 helpers"]');
    expect(counted?.textContent).toContain("x3");
    expect(counted?.querySelector('[data-shape="circle"] svg')).toBeTruthy();
    expect(block.textContent).not.toContain("x1");
  } finally { view.destroy(); }
});

test("a new receipt without any helper results clears the earlier checks", () => {
  const helpers = checks(["a", "fetch.denied"], ["a", "receipt.ready"], ["a", "receipt.ready"]);
  expect(helpers.size).toBe(0);
});

test("show only reported checks from the newest attempt, even on a compact receipt", () => {
  media(true);
  const root = document.createElement("div");
  const helpers = checks(["a", "download.cut"], ["b", "fetch.denied"], ["a", "receipt.ready"],
    ["a", "policy.loaded"], ["a", "regrant.allowed"], ["a", "policy.loaded"],
    ["a", "fetch.not_denied"], ["a", "fetch.denied"]);
  const view = createReceipt(root, { rebuilt: 4, already_sent: 1 }, { helpers });
  expect(root.querySelector("section section")?.textContent).toBe("ChecksNew requestBlocked");
  view.destroy();
});

test.each(["N", "K", "F", "pending", "unverified"])("require a non-null %s", key => {
  media(true);
  for (const value of [undefined, null]) {
    const root = document.createElement("div");
    const view = createReceipt(root, {
      ...base, takeback: "complete", N: 9, pending: 0, unverified: 0, [key]: value,
    });
    expect.soft(root.querySelector("h2")?.textContent).toBe("Not finished");
    view.destroy();
  }
});

test.each([
  ["complete", "Taken back"], ["already_taken_back", "Taken back"],
  ["no_helpers", "Taken back"], ["incomplete", "Not finished"],
  ["superseded", "Replaced"], ["<other>", "Unknown"], ["constructor", "Unknown"],
])("use takeback for %s when counts are settled", (takeback, expected) => {
  media(true);
  const root = document.createElement("div");
  const view = createReceipt(root, { ...base, takeback, N: 9, pending: 0, unverified: 0 });
  expect(root.querySelector("h2")?.textContent).toBe(expected);
  expect(root.textContent?.includes("No helper started")).toBe(takeback === "no_helpers");
  expect(!!root.querySelector("button")).toBe(takeback === "incomplete");
  if (expected === "Unknown") expect(root.textContent).toContain(takeback);
  expect(root.querySelector("other")).toBeNull();
  if (expected !== "Taken back") expect(root.textContent).not.toContain("Taken back");
  view.destroy();
});

for (const takeback of ["complete", "already_taken_back", "no_helpers"]) {
  test.each([[0, 0], [1, 0], [0, 1]])(
    `offer retry for ${takeback} with N=10, K+F=9, pending=%i and unverified=%i`, (pending, unverified) => {
      media(true);
      const root = document.createElement("div");
      const onRetry = vi.fn();
      const view = createReceipt(root, { ...base, takeback, N: 10, pending, unverified }, { onRetry });
      expect.soft(root.querySelector("h2")?.textContent).toBe("Not finished");
      expect.soft(root.textContent).not.toContain("Taken back");
      expect.soft(root.textContent?.includes("Counts do not add up")).toBe(pending + unverified === 0);
      root.querySelector("button")?.click();
      view.destroy();
      expect(onRetry).toHaveBeenCalledOnce();
    },
  );
}

test("show final counts without motion and stamp only explicit card outcomes", () => {
  media(true);
  const root = document.createElement("div");
  const view = createReceipt(root, { ...base, S: 4, U: 77, U_changed: 0, U_unknown: 0, D: 0 });
  const text = (selector: string) => [...root.querySelectorAll(selector)].map(el => el.textContent);
  expect(text("dt")).toEqual([
    "Cards affected", "Rebuilt clean", "Not rebuilt", "Pending", "Unverified",
    "Already sent (demo)", "Other items unchanged", "Released after take-back (demo)",
  ]);
  expect(text("dd")).toEqual(["12", "6", "3", "1", "2", "4", "77", "0"]);
  expect(root.textContent).toContain("6 + 3 + 1 + 2 = 12");
  expect(root.textContent).not.toContain("Checks");
  expect(root.textContent).not.toContain("Other items changed");
  expect(text("li [data-stamp]")).toEqual(["Sent (demo)", "Rebuilt", "Not rebuilt yet"]);
  const rows = [...root.querySelectorAll("li")].map(el => el.firstChild?.textContent);
  expect(rows).toEqual(["Card 1", "Card 2", "Card 3", "Card 4"]);
  expect(root.querySelector(".landing, .peeling, .rebuild-cover")).toBeNull();
  expect(vi.getTimerCount()).toBe(0);
  view.destroy();
});

test("list each card of the wall once, without its replacement", () => {
  media(true);
  const root = document.createElement("div");
  const view = createReceipt(root, {
    ...base, N: 2, K: 1, F: 1, pending: 0, unverified: 0, takeback: "complete",
    rows: [
      { old_version_id: 2, replacement_version_id: 4, status: "passed" },
      { old_version_id: 3, replacement_version_id: 5, status: "failed" },
    ],
    cards: [
      { card: "c1", state: "already_sent" }, { card: "c2", state: "rebuilt" },
      { card: "c3", state: "not_rebuilt" }, { card: "c4", state: "rebuilt" },
      { card: "c5", state: "not_rebuilt" },
    ],
  });
  expect([...root.querySelectorAll("li")].map(el => el.textContent)).toEqual([
    "Card 1Sent (demo)", "Card 2Rebuilt", "Card 3Not rebuilt yet",
  ]);
  view.destroy();
});

test("show the result of a stopped card's replacement, or say that it was not made", () => {
  media(true);
  const root = document.createElement("div");
  const view = createReceipt(root, {
    ...base, N: 2, K: 1, F: 1, pending: 0, unverified: 0, takeback: "complete",
    rows: [
      { old_version_id: 1, replacement_version_id: 4, status: "passed" },
      { old_version_id: 2, replacement_version_id: 5, status: "failed" },
    ],
    cards: [
      { card: "c1", state: "failed" }, { card: "c2", state: "failed" }, { card: "c3", state: "failed" },
      { card: "c4", state: "rebuilt" }, { card: "c5", state: "not_rebuilt" },
    ],
  });
  expect([...root.querySelectorAll("li")].map(el => el.textContent)).toEqual([
    "Card 1Rebuilt", "Card 2Not rebuilt yet", "Card 3Not made",
  ]);
  view.destroy();
});

test.each([{ F: 2 }, { N: "12" }, { K: -1, F: 13 }, { N: undefined }, { pending: "1" }, { unverified: -2 }])(
  "replace mismatched or invalid counters with an explicit warning %j", patch => {
    media();
    const root = document.createElement("div");
    const view = createReceipt(root, { ...base, ...patch });
    expect(root.textContent).toContain("Counts do not add up");
    expect(root.querySelector("dl")).toBeNull();
    expect(root.textContent).not.toContain("12");
    expect(root.textContent).toContain("Sent (demo)");
    view.destroy();
  },
);

test("name the items without the picture and show whether they changed", () => {
  media(true);
  const root = document.createElement("div");
  const view = createReceipt(root, {
    ...base, N: 1, K: 1, F: 0, pending: 0, unverified: 0, U: 1, U_changed: 1, takeback: "complete",
    cards: [
      { card: "c1", state: "rebuilt" },
      { card: "c7", template: "envelope-v1", state: "unchanged" },
      { card: "c8", template: "tag-v1", state: "changed" },
      { card: "c9", template: "tag-v1", state: "unknown" },
    ],
  });
  const rows = [...root.querySelectorAll("li")];
  expect(rows.map(row => row.textContent)).toEqual([
    "Card 1Rebuilt", "EnvelopeUnchanged", "TagChanged", "TagNot checked",
  ]);
  expect(rows.map(row => row.querySelector<HTMLElement>("[data-verdict]")?.dataset.verdict))
    .toEqual(["rebuilt", "unchanged", "changed", "unchecked"]);
  view.destroy();
});

test("count up and stop immediately on a change to reduced motion", () => {
  const motion = media();
  const root = document.createElement("div");
  const view = createReceipt(root, { ...base, K: 9, pending: 0, unverified: 0 });
  expect(root.querySelectorAll("dd")).toHaveLength(3);
  const n = root.querySelector("dd")!;
  expect(n.textContent).toBe("0");
  vi.advanceTimersByTime(durations.counterRoll / 2);
  expect(Number(n.textContent)).toBeGreaterThan(0);
  expect(Number(n.textContent)).toBeLessThan(base.N);
  motion.set(true);
  expect(n.textContent).toBe("12");
  expect(vi.getTimerCount()).toBe(0);
  view.destroy();
});

test("finish all counters, and detach retry and cancel frames on destroy", () => {
  media();
  const root = document.createElement("div");
  const onRetry = vi.fn();
  const view = createReceipt(root, base, { onRetry });
  vi.runAllTimers();
  expect([...root.querySelectorAll("dd")].map(el => el.textContent)).toEqual(["12", "6", "3", "1", "2"]);
  const retry = root.querySelector("button")!;
  expect(retry.textContent).toBe("Try again");
  retry.click();
  view.destroy();
  retry.click();
  expect(onRetry).toHaveBeenCalledOnce();
  const again = createReceipt(root, base);
  again.destroy();
  expect(root.childElementCount).toBe(0);
});

test("pending and unverified cards count toward the total", () => {
  media(true);
  const root = document.createElement("div");
  const view = createReceipt(root, { ...base, N: 9, K: 9, F: 0, pending: 0, unverified: 0 });
  expect(root.textContent).toContain("9 + 0 = 9");
  expect(root.textContent).not.toContain("Counts do not add up");
  expect([...root.querySelectorAll("dt")].map(el => el.textContent)).not.toContain("Pending");
  view.destroy();
});

test("a zero release after the take-back is shown, never hidden", () => {
  media(true);
  const root = document.createElement("div");
  const view = createReceipt(root, { ...base, U: 0, D: 0 });
  const pairs = [...root.querySelectorAll("dl > div")].map(group => group.textContent);
  expect(pairs).toContain("Released after take-back (demo)0");
  expect(pairs).toContain("Other items unchanged0");
  view.destroy();
});

test("changed or unchecked other items are shown when present", () => {
  media(true);
  const root = document.createElement("div");
  const view = createReceipt(root, { ...base, U: 5, U_changed: 1, U_unknown: 2, D: 1 });
  const pairs = [...root.querySelectorAll("dl > div")].map(group => group.textContent);
  expect(pairs).toEqual(expect.arrayContaining([
    "Other items unchanged5", "Other items changed1", "Other items unchecked2", "Released after take-back (demo)1",
  ]));
  view.destroy();
});

test("a receipt without the extra totals shows only the card counts", () => {
  media(true);
  const root = document.createElement("div");
  const view = createReceipt(root, base);
  expect([...root.querySelectorAll("dt")].map(el => el.textContent)).toEqual([
    "Cards affected", "Rebuilt clean", "Not rebuilt", "Pending", "Unverified",
  ]);
  view.destroy();
});

for (const selector of [".card-receipt", ".card-wall"]) {
  test.each(["ready", "failed", "done"])("retry from " + selector + " with %s", async state => {
    media(true);
    const root = document.createElement("main");
    const requests: string[] = [];
    const path = "/v1/workshops/test/";
    const latest = { ...base, state: "done", takeback: "complete", N: 9, pending: 0, unverified: 0,
      rows: [{ old_version_id: 1, replacement_version_id: 14 }], cards: [{ card: "c14", state: "rebuilt" }] };
    const api = new Api({ workshop_id: "test", token: crypto.randomUUID() }, "https://test.invalid", async request => {
      const url = new URL(request.url);
      requests.push(request.method + " " + url.pathname + url.search);
      if (url.pathname.endsWith("/events")) {
        const fact = { ...event("download.cut", { helper: "helper-1" }, 5), name: "download.not_cut" };
        const log = [fact, event("receipt.ready", { status: "complete" }, 6)];
        return new Response(log.map(item => JSON.stringify(item)).join("\n"));
      }
      if (request.method === "POST") return Response.json({ status: "complete" });
      return Response.json(requests.length === 1 && state !== "done" ? { ...base, state } : latest);
    });
    const view = createTakebackWall(root, api);
    view.apply(event("card.queued", { card: "c1", helper: "helper-1", picture: true, template: "foil" }));
    view.apply(event("takeback.committed", { revision: 2 }, 2));
    view.apply(event("card.not_rebuilt", { card: "c9", replaces: "c1", reason: "failed" }, 3));
    view.apply(event("receipt.ready", { status: "incomplete" }, 4));
    view.show(base);
    root.querySelector<HTMLButtonElement>(selector + " button")!.click();
    await vi.waitFor(() => expect(root.querySelector("h2")?.textContent).toBe("Taken back"));
    const expected = ["GET " + path + "receipt"];
    if (state !== "done") expected.push("POST " + path + "takeback",
      "GET " + path + "events?after=4&wait=20", "GET " + path + "receipt");
    expect(requests).toEqual(expected);
    if (state !== "done") {
      expect(root.querySelector(".card-wall [data-stamp=not_cut]")).toBeTruthy();
      expect(root.querySelector(".card-receipt [data-stamp=not_cut]")).toBeTruthy();
    }
    expect(root.querySelector("[data-card=c14]")).toBeTruthy();
    view.destroy();
  });
}

test("use the row result when a stopped card's replacement is missing", () => {
  media(true);
  const root = document.createElement("div");
  const view = createReceipt(root, {
    ...base, N: 5, K: 2, F: 1, pending: 1, unverified: 1,
    rows: ["passed", "failed", "pending", "unverified", "passed"].map((status, i) =>
      ({ old_version_id: i + 1, replacement_version_id: i + 6, status })),
    cards: [...["c1", "c2", "c3", "c4", "c5"].map(card => ({ card, state: "failed" })),
      { card: "c10", state: "not_rebuilt" }],
  });
  expect([...root.querySelectorAll("li")].map(el => el.textContent)).toEqual([
    "Card 1Rebuilt", "Card 2Not rebuilt yet", "Card 3Pending", "Card 4Unverified", "Card 5Not rebuilt yet",
  ]);
  view.destroy();
});
