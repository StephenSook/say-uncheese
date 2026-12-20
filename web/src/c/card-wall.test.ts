import { expect, test, vi } from "vitest";
import { durations as d } from "../base/tokens.gen";
import { createCardWall, wallState } from "./card-wall";
import { event, media } from "./test-support";

const helper = "helper-1";
const other = "helper-2";
const queue = (card: string, seq: number, owner = helper) =>
  event("card.queued", { card, helper: owner, template: "globe", picture: true }, seq);
const first = queue("c1", 1);
const made = event("card.made", { card: "c1", helper }, 3);
const back = event("takeback.committed", { revision: 1 }, 6);
const rebuilt = event("card.rebuilt", { replaces: "c1", card: "c3" }, 12);
const sent = event("card.released", { card: "c1" }, 13);
const complete = [
  first, event("card.fetching", { card: "c1", helper }, 2), made, queue("c2", 4, other),
  event("card.released", { card: "c2" }, 5), back,
  event("policy.loaded", { helper }, 7), event("download.cut", { helper }, 8),
  event("fetch.denied", { helper }, 9), event("regrant.refused", { helper }, 10),
  event("card.none_unsent", { helper: other }, 11), rebuilt,
  event("receipt.ready", { status: "complete" }, 13),
];

function setup(reduce = false) {
  const motion = media(reduce);
  const root = document.createElement("main"), onRetry = vi.fn();
  const wall = createCardWall(root, { onRetry });
  return { ...wall, root, motion, onRetry };
}

test("clear every helper on the next attempt live and on replay", () => {
  const s = setup(true);
  const log = [first, queue("c2", 2, other), back,
    { ...back, name: "download.not_cut", data: { helper }, seq: 7 },
    event("card.none_unsent", { helper }, 8),
    event("receipt.ready", { status: "incomplete" }, 9),
    event("policy.loaded", { helper: other }, 10),
    event("download.cut", { helper: other }, 11),
    event("receipt.ready", { status: "complete" }, 12)];
  log.slice(0, 6).forEach(s.apply);
  expect(s.root.querySelector("[data-stamp=not_cut]")).toBeTruthy();
  log.slice(6).forEach(s.apply);
  expect.soft(s.root.querySelector("[data-stamp=not_cut]")).toBeNull();
  expect.soft(s.root.querySelector("[aria-live]")?.textContent).not.toContain("Not stopped");
  expect.soft(s.root.querySelector(".card-wall")?.textContent).not.toContain("Nothing unsent");
  expect(s.root.querySelector("[data-card=c2] [data-stamp=cut]")).toBeTruthy();
  expect.soft(wallState(log).tiles.map(t => t.stamps)).toEqual([[], ["cut"]]);
  expect.soft(wallState(log).noneUnsent).toEqual([]);
  s.destroy();
});

test("follow reported stages and match replacement and helper facts in sequence order", () => {
  for (const [i, state] of ["queued", "fetching", "made"].entries()) {
    expect(wallState(complete.slice(0, i + 1)).tiles[0]?.state).toBe(state);
  }
  const result = wallState(complete);
  expect(result.tiles).toMatchObject([
    { id: "c1", current: "c3", helper, picture: true, template: "globe", state: "rebuilt",
      stamps: ["rebuilt"] },
    { id: "c2", current: "c2", state: "sent", stamps: ["sent"] },
  ]);
  expect(result.noneUnsent).toEqual([other]);
  expect(wallState([...complete, ...complete].reverse())).toEqual(result);
});

test("ignore unknown cards, stale stages, unknown events and early helper facts", () => {
  const expected = wallState([first, made, back]);
  expect(expected.tiles).toMatchObject([{ state: "made", stamps: [] }]);
  expect(wallState([first, made, event("fetch.denied", { helper }, 4), back,
    event("card.fetching", { card: "c1" }, 7),
    event("card.rebuilt", { replaces: "missing", card: "c3" }, 8),
    { ...made, seq: 9, name: "other" },
  ])).toEqual(expected);
});

test("show negative and unchecked results only for their helper", () => {
  const facts = (names: string[]) => wallState([first, queue("c2", 2, other), back,
    ...names.map((name, i) => ({ name, seq: i + 7, data: { helper }, time: back.time })),
  ]).tiles.map(tile => tile.stamps);
  expect(facts(["download.not_cut", "fetch.not_denied", "regrant.allowed"]))
    .toEqual([["not_cut", "not_denied", "allowed"], []]);
  for (const name of ["fetch.could_not_check", "regrant.could_not_check"]) {
    expect(facts(["download.none_open", name])).toEqual([["unchecked"], []]);
  }
});

test("show only the latest routine check in event order until the card has a result", () => {
  const log = [first, made, back, event("download.none_open", { helper }, 7),
    event("fetch.denied", { helper }, 8), event("regrant.refused", { helper }, 9),
    event("fetch.denied", { helper }, 10)];
  const stamps = (end: number) => wallState(log.slice(0, end).reverse()).tiles[0]?.stamps;
  expect(stamps(4)).toEqual([]);
  expect(stamps(5)).toEqual(["denied"]);
  expect(stamps(6)).toEqual(["refused"]);
  expect(stamps(7)).toEqual(["denied"]);
  expect(wallState([...log, rebuilt]).tiles[0]?.stamps).toEqual(["rebuilt"]);
  expect(wallState([...log, sent]).tiles[0]?.stamps).toEqual(["sent"]);
});

test("keep warnings beside either rebuild result", () => {
  const log = [first, made, back, event("download.not_cut", { helper }, 7),
    event("fetch.not_denied", { helper }, 8), event("regrant.allowed", { helper }, 9),
    event("card.not_rebuilt", { card: "c1" }, 10)];
  expect(wallState(log).tiles[0]?.stamps).toEqual(["not_cut", "not_denied", "allowed", "not_rebuilt"]);
  expect(wallState([...log, event("fetch.could_not_check", { helper }, 11), rebuilt]).tiles[0]?.stamps)
    .toEqual(["not_cut", "allowed", "unchecked", "rebuilt"]);
});

test("announce each helper stamp once across tiles and replays, including reduced swaps", () => {
  const s = setup(true);
  const events = [...complete.slice(0, -1), queue("c4", 14), event("card.none_unsent", { helper: "helper-3" }, 15)];
  events.forEach(s.apply);
  events.forEach(s.apply);
  expect(s.root.querySelectorAll("[data-stamp=cut]")).toHaveLength(1);
  expect(s.root.querySelector("[data-card=c4] [data-stamp=cut]")).toBeTruthy();
  expect(s.root.querySelectorAll("[data-stamp=rebuilt]")).toHaveLength(1);
  expect(s.root.querySelector("[data-card=c3]")).toBeTruthy();
  expect(s.root.textContent).toContain("Nothing unsent");
  expect(s.root.textContent).toContain("helper-3");
  expect(s.root.querySelector("[aria-live=polite]")?.textContent?.match(/Stopped by OpenShell/g)).toHaveLength(1);
  expect(s.root.querySelector(".peeling,.rebuild-cover,.landing")).toBeNull();
  s.destroy();
  s.apply(first);
  expect(s.root.childElementCount).toBe(0);
});

test.each([false, true])("show the rebuilt card at once on a late queue event (reduced motion %s)", reduce => {
  const s = setup(reduce);
  try {
    [made, back, rebuilt, first].forEach(s.apply);
    const tile = s.root.querySelector("li")!;
    expect(tile.querySelector("[data-stamp=rebuilt]")).toBeTruthy();
    expect(tile.dataset.card).toBe("c3");
    expect(tile.querySelector("strong")?.textContent).toBe("c3");
  } finally { s.destroy(); }
});

test("late releases never peel or sweep, even with legacy ids and a later rebuild", () => {
  const s = setup();
  [first, made, back].forEach(s.apply);
  expect(s.root.querySelector(".peeling")).toBeNull();
  s.apply({ ...sent, data: { card_id: "c1" } });
  s.apply({ ...rebuilt, seq: 14 });
  expect(s.root.textContent).toContain("Sent (demo)");
  expect(s.root.querySelector(".sticker")).toBeTruthy();
  expect(s.root.querySelector(".peeling,.rebuild-cover")).toBeNull();
  s.destroy();
});

test("peel once on rebuild, swap under cover and cancel a running sweep on release", () => {
  const s = setup();
  [first, made, back, rebuilt, rebuilt].forEach(s.apply);
  expect(s.root.querySelectorAll(".peeling")).toHaveLength(1);
  expect(s.root.querySelectorAll(".rebuild-cover")).toHaveLength(1);
  vi.advanceTimersByTime(d.rebuildWave);
  expect(s.root.querySelector("[data-card=c3]")).toBeTruthy();
  s.apply(sent);
  expect(s.root.querySelector(".peeling,.rebuild-cover,[data-stamp=rebuilt]")).toBeNull();
  expect(s.root.querySelector("[data-card=c1]")?.textContent).toContain("Sent (demo)");
  s.destroy();
});

test("show a plain reason, clear retry on success and detach its listener", () => {
  const s = setup();
  // The server's payload: the failed replacement's own ID, and the original card in replaces.
  [first, made, back, event("card.not_rebuilt", { card: "c4", replaces: "c1", reason: "render_failed" }, 7)]
    .forEach(s.apply);
  expect(s.root.textContent).toContain("Not rebuilt yet");
  expect(s.root.textContent).toContain("render failed");
  const button = s.root.querySelector("button")!;
  expect(button.textContent).toBe("Try again");
  button.click();
  s.apply(rebuilt);
  expect(s.root.querySelector("button")).toBeNull();
  s.destroy();
  button.click();
  expect(s.onRetry).toHaveBeenCalledOnce();
});


test("a failed rebuild that names a sent card leaves it Sent", () => {
  const state = wallState([first, made, event("card.released", { card: "c1" }, 4), back,
    event("card.not_rebuilt", { card: "c4", replaces: "c1", reason: "failed" }, 7)]);
  expect(state.tiles[0]).toMatchObject({ id: "c1", state: "sent" });
  expect(state.tiles[0]!.stamps).not.toContain("not_rebuilt");
});

test("a failed rebuild without replaces still marks the card it names", () => {
  const state = wallState([first, made, back, event("card.not_rebuilt", { card: "c1", reason: "failed" }, 7)]);
  expect(state.tiles[0]).toMatchObject({ id: "c1", state: "not_rebuilt" });
});

test("a late release applied live after the rebuild still leaves the card Sent", () => {
  const s = setup(true);
  [first, made, back, rebuilt].forEach(s.apply);
  expect(s.root.querySelector("[data-card=c3]")).toBeTruthy();
  s.apply(event("card.released", { card: "c1" }, 5));
  const tile = s.root.querySelector("li[data-state]") as HTMLElement;
  expect(tile.dataset.state).toBe("sent");
  expect(tile.textContent).toContain("Sent (demo)");
  expect(s.root.querySelector("[data-stamp=rebuilt]")).toBeNull();
  s.apply(event("card.released", { card: "c1" }, 5));
  expect(s.root.querySelectorAll("li[data-state]")).toHaveLength(1);
  s.destroy();
});

const row = (old_version_id: number, replacement_version_id: number) =>
  ({ old_version_id, replacement_version_id });
const cards = ["c1", "c2", "c14"].map(card => ({ card, state: "rebuilt" }));

test("new receipt rows update a rebuilt tile but never a sent card, even during a sweep", () => {
  const latest = { cards, rows: [row(1, 14), row(2, 15)] };
  expect.soft(wallState(complete, latest).tiles.map(t => t.current)).toEqual(["c14", "c2"]);
  const s = setup();
  complete.forEach(s.apply);
  s.reconcile(latest);
  vi.runAllTimers();
  expect(s.root.querySelector("[data-card=c14]")).toBeTruthy();
  s.destroy();
});

test("only promote originals with known, unique replacement IDs", () => {
  const log = [first, queue("c2", 2), back];
  for (const rows of [[], [row(1, 0)], [row(1, -1)], [row(1, 2)], [row(1, 1.5)],
    [row(1, 14), row(2, 14)], [row(1, 13), row(1, 14)]]) {
    expect(wallState(log, { cards, rows }).tiles.map(t => t.current)).toEqual(["c1", "c2"]);
  }
  expect(wallState(log, { cards, rows: [row(1, 14)] }).tiles[0])
    .toMatchObject({ state: "rebuilt", current: "c14" });
  const failed = event("card.not_rebuilt", { replaces: "c1", card: "c14", reason: "failed" }, 7);
  expect(wallState([...log, failed], { cards }).tiles[0]?.current).toBe("c14");
});

test("invalid event IDs never become replacement previews", () => {
  const bad = event("card.rebuilt", { replaces: "c1", card: "c0" }, 7);
  expect(wallState([first, back, bad]).tiles[0]?.current).toBe("c1");
});

test("put a stopped download on the card that its helper never finished", () => {
  const log = [first, queue("c2", 2), queue("c3", 3, other), event("card.made", { card: "c1", helper }, 4),
    event("card.failed", { card: "c2", helper }, 5), back, event("download.cut", { helper }, 7),
    event("regrant.refused", { helper }, 8), event("download.none_open", { helper: other }, 9)];
  expect(wallState(log).tiles.map(t => t.stamps)).toEqual([["refused"], ["cut", "refused"], []]);
  expect(wallState([...log, event("card.rebuilt", { replaces: "c2", card: "c4" }, 10)])
    .tiles.map(t => t.stamps)).toEqual([["refused"], ["cut", "rebuilt"], []]);
  const before = [first, queue("c2", 2), event("card.failed", { card: "c1", helper }, 3),
    event("card.made", { card: "c2", helper }, 4), back, event("download.cut", { helper }, 7)];
  // An earlier failure says nothing about a download that is open now.
  expect(wallState(before).tiles.map(t => t.stamps)).toEqual([["cut"], []]);
});

test("drop a helper's facts when its policy loads again", () => {
  const log = [first, queue("c2", 2, other), back, event("policy.loaded", { helper }, 7),
    event("download.cut", { helper }, 8), event("regrant.refused", { helper: other }, 9),
    event("policy.loaded", { helper }, 10)];
  expect(wallState(log).tiles.map(t => t.stamps)).toEqual([[], ["refused"]]);
  expect(wallState([...log, event("download.not_cut", { helper }, 11)]).tiles[0]!.stamps).toEqual(["not_cut"]);
});

test.each(["card.not_rebuilt", "card.rebuilt"] as const)("replace an earlier rebuild with %s for the original card", name => {
  const s = setup(true);
  try {
    const log = [first, made, back, rebuilt];
    log.forEach(s.apply);
    expect(s.root.querySelector("[data-card=c3]")).toBeTruthy();
    const next = event(name, { replaces: "c1", card: "c4", reason: "render_failed" }, 14);
    s.apply(next);
    const failed = name === "card.not_rebuilt";
    const current = failed ? "c1" : "c4";
    const state = failed ? "not_rebuilt" : "rebuilt";
    expect.soft(wallState([...log, next]).tiles).toMatchObject([{ current, state, stamps: [state] }]);
    const tile = s.root.querySelector("li")!;
    expect.soft(tile.dataset.card).toBe(current);
    expect.soft(tile.dataset.state).toBe(state);
    if (failed) expect.soft(tile.textContent).toContain("render failed");
    const stamp = tile.querySelector("[data-stamp]");
    s.apply(next);
    s.apply({ ...next, seq: 15 });
    expect(tile.querySelector("[data-stamp]")).toBe(stamp);
    expect(s.root.querySelectorAll("[data-stamp]")).toHaveLength(1);
  } finally { s.destroy(); }
});

test("retire a card retry when the workshop is done", () => {
  const s = setup(true);
  try {
    [first, back, event("card.not_rebuilt", { card: "c4", replaces: "c1" }, 7)].forEach(s.apply);
    const retry = s.root.querySelector("button")!;
    s.apply(event("receipt.ready", { status: "complete" }, 8));
    expect(s.root.textContent).toContain("Not rebuilt yet");
    expect(s.root.querySelector("button")).toBeNull();
    retry.click();
    expect(s.onRetry).not.toHaveBeenCalled();
  } finally { s.destroy(); }
});
