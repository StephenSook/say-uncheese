// @vitest-environment node
import { expect, test } from "vitest";
import type { WorkshopEvent } from "../api/events";
import { advance, initial, receive, type State } from "./flow";

const helper = "helper-1";
const cards = advance(advance(initial, "upload"), "grant");
function send(state: State, name: WorkshopEvent["name"], data: Record<string, unknown>) {
  return receive(state, { name, seq: state.after + 1, time: new Date().toISOString(), data });
}

test("only a ready receipt opens", () => {
  expect(advance(initial, "upload").screen).toBe("upload");
  expect(cards.screen).toBe("cards");
  const taken = advance(cards, "takeback");
  expect(taken.screen).toBe("takeback");
  expect(advance(taken, "receipt")).toBe(taken);
  const ready = send(taken, "receipt.ready", { status: "complete" });
  expect(advance(ready, "receipt").screen).toBe("receipt");
  expect(initial.tiles).toEqual([]);
});

test("ignore stale and future sequence numbers", () => {
  for (const seq of [0, 2]) {
    expect(receive(initial, { seq, name: "receipt.ready", data: {}, time: new Date().toISOString() }))
      .toBe(initial);
  }
});

test("ignore unknown targets and never fall back to helper for a missing card", () => {
  const state = send(cards, "card.queued", { card: "c1", helper, template: "star", picture: true });
  expect(state.tiles[0]?.stamps).toEqual([]);
  for (const name of ["card.made", "card.released"] as const) {
    for (const card of [undefined, 2, "", "bad", "c-1", "c2/"]) {
      expect(send(state, name, { card, helper }).tiles).toEqual(state.tiles);
    }
  }
  expect(send(state, "card.fetching", { card: "c2", helper }).tiles).toEqual(state.tiles);
  expect(send(state, "card.not_rebuilt", { card: "c2", reason: "failed" }).tiles).toEqual(state.tiles);
  expect(send(state, "card.rebuilt", { card: "c3", replaces: "c2" }).tiles).toEqual(state.tiles);
  expect(send(state, "card.released", { card: "c2", recipient: "mock-recipient" }).tiles[1])
    .toMatchObject({ id: "c2", released: true, stamps: ["Has your photo"] });
});

test("keep plain cards free of photo and helper stamps", () => {
  let state = send(cards, "card.queued", { card: "c1", helper, template: "tag", picture: false });
  state = send(state, "card.made", { card: "c1", helper });
  state = send(state, "takeback.committed", { revision: 1 });
  state = send(state, "download.cut", { helper });
  expect(state.tiles[0]?.stamps).toEqual([]);
  state = send(state, "card.released", { card: "c1", recipient: "mock-recipient" });
  expect(state.tiles[0]).toMatchObject({ picture: false, released: true, stamps: [] });
});

test.each([
  ["download.cut", "Stopped by OpenShell"], ["regrant.refused", "Refused"],
  ["download.not_cut", "Not stopped"], ["regrant.allowed", "Not refused"],
  ["fetch.not_denied", "Not blocked"], ["fetch.could_not_check", "Couldn't check"],
  ["regrant.could_not_check", "Couldn't check"],
] as const)("limit %s to this helper's unsent pictures", (name, stamp) => {
  let state = send(cards, "card.made", { card: "c1", helper });
  state = send(state, "card.released", { card: "c1", recipient: "mock-recipient" });
  state = send(state, "card.made", { card: "c2", helper });
  state = send(state, "card.made", { card: "c3", helper: "helper-2" });
  state = send(state, "card.queued", { card: "c4", helper, template: "star", picture: true });
  const early = send(advance(state, "takeback"), name, { helper });
  expect(early.tiles).toEqual(state.tiles);
  state = send(early, "takeback.committed", { revision: 1 });
  expect(state.tiles).toEqual(early.tiles);
  state = send(state, name, { helper });
  expect(state.tiles.map(t => t.stamps)).toEqual([
    ["Has your photo"], name === "download.cut" ? ["Has your photo"] : ["Has your photo", stamp],
    ["Has your photo"], [stamp],
  ]);
  for (const fact of ["download.none_open", "card.none_unsent", "fetch.denied"] as const) {
    expect(send(state, fact, { helper }).tiles).toEqual(state.tiles);
  }
});

test("put a stopped download on the card that its helper never finished", () => {
  let state = send(cards, "card.made", { card: "c1", helper });
  state = send(state, "card.queued", { card: "c2", helper, template: "foil", picture: true });
  state = send(state, "card.queued", { card: "c3", helper, template: "post", picture: true });
  state = send(state, "card.failed", { card: "c2", helper });
  state = send(state, "takeback.committed", { revision: 1 });
  state = send(send(state, "download.cut", { helper }), "regrant.refused", { helper });
  expect(state.tiles.map(t => t.stamps)).toEqual([
    ["Has your photo", "Refused"], ["Not made", "Stopped by OpenShell"], ["Refused"],
  ]);
});

test.each([
  "policy.loaded", "download.none_open", "fetch.denied", "card.none_unsent", "regrant.allowed",
] as const)("clear all earlier helper facts once when replay reaches %s", first => {
  let state = send(cards, "card.made", { card: "c1", helper });
  state = send(state, "card.made", { card: "c2", helper: "helper-2" });
  state = send(state, "takeback.committed", { revision: 1 });
  state = send(state, "regrant.refused", { helper });
  state = send(state, "fetch.not_denied", { helper: "helper-2" });
  state = send(state, "card.rebuilt", { card: "c3", replaces: "c2" });
  state = send(state, "receipt.ready", { status: "incomplete" });
  expect(state.tiles[1]?.stamps).toEqual(["Not blocked", "Rebuilt"]);
  state = send(state, first, { helper });
  const stamps = first === "regrant.allowed" ? ["Has your photo", "Not refused"] : ["Has your photo"];
  expect(state.tiles.map(t => [t.id, t.stamps])).toEqual([["c1", stamps], ["c3", ["Rebuilt"]]]);
  state = send(state, "fetch.not_denied", { helper });
  state = send(state, "policy.loaded", { helper: "helper-2" });
  expect(state.tiles[0]?.stamps).toEqual([...stamps, "Not blocked"]);
});

test("drop a helper's facts when its policy loads again", () => {
  let state = send(cards, "card.made", { card: "c1", helper });
  state = send(state, "card.made", { card: "c2", helper: "helper-2" });
  state = send(send(state, "takeback.committed", { revision: 1 }), "policy.loaded", { helper });
  state = send(send(state, "download.cut", { helper }), "regrant.refused", { helper: "helper-2" });
  state = send(state, "policy.loaded", { helper });
  expect(state.tiles.map(t => t.stamps)).toEqual([["Has your photo"], ["Has your photo", "Refused"]]);
  state = send(state, "download.not_cut", { helper });
  expect(state.tiles[0]?.stamps).toEqual(["Has your photo", "Not stopped"]);
});

test.each([
  { card: "c9", replaces: "c2", reason: "failed" },
  { card: "c2", reason: "failed" },
])("keep a failed rebuild on its original tile for %j", failure => {
  let state = send(cards, "card.queued", { card: "c1", helper, template: "star", picture: true });
  state = send(state, "card.made", { card: "c2", helper: "helper-2" });
  state = send(state, "takeback.committed", { revision: 1 });
  state = send(state, "download.cut", { helper });
  state = send(state, "regrant.refused", { helper });
  state = send(state, "card.rebuilt", { card: "c3", replaces: "c1" });
  state = send(state, "card.not_rebuilt", failure);
  expect(state.tiles.map(t => [t.id, t.stamps])).toEqual([
    ["c3", ["Stopped by OpenShell", "Refused", "Rebuilt"]], ["c2", ["Not rebuilt yet"]],
  ]);
});

test("let the newest rebuild result win on the first card's tile", () => {
  let state = send(cards, "card.queued", { card: "c1", helper, template: "star", picture: true });
  state = send(state, "takeback.committed", { revision: 1 });
  state = send(send(state, "policy.loaded", { helper }), "regrant.refused", { helper });
  state = send(state, "card.rebuilt", { card: "c3", replaces: "c1" });
  expect(state.tiles).toMatchObject([{ id: "c3", stamps: ["Refused", "Rebuilt"] }]);
  // A second try loads the policy again. What the first try saw no longer counts.
  state = send(state, "policy.loaded", { helper });
  expect(state.tiles[0]?.stamps).toEqual(["Rebuilt"]);
  state = send(state, "card.rebuilt", { card: "c5", replaces: "c1" });
  expect(state.tiles).toMatchObject([{ id: "c5", original: { id: "c1" }, stamps: ["Rebuilt"] }]);
  expect(send(state, "card.rebuilt", { card: "c5", replaces: "c1" }).tiles).toEqual(state.tiles);
  state = send(state, "card.not_rebuilt", { card: "c6", replaces: "c1", reason: "failed" });
  expect(state.tiles).toEqual([
    { id: "c1", helper, picture: true, released: false, stamps: ["Not rebuilt yet"] },
  ]);
  state = send(state, "card.rebuilt", { card: "c7", replaces: "c1" });
  expect(state.tiles).toMatchObject([{ id: "c7", stamps: ["Rebuilt"] }]);
});
