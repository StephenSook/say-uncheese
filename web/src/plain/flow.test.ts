// @vitest-environment node
import { expect, test } from "vitest";
import type { WorkshopEvent } from "../api/events";
import { advance, initial, receive } from "./flow";

test("only delivered events change tiles, and only a ready receipt opens", () => {
  const upload = advance(initial, "upload");
  expect(upload.screen).toBe("upload");
  const cards = advance(upload, "grant");
  expect(cards.screen).toBe("cards");
  let state = advance(cards, "receipt");
  expect(state).toBe(cards);
  const next = (name: WorkshopEvent["name"], data = {}) => {
    state = receive(state, { name, seq: state.after + 1, time: new Date().toISOString(), data });
  };
  next("card.queued", { card_id: "one", helper: "a" });
  expect(state.tiles[0]?.stamps).toEqual([]);
  next("card.made", { card_id: "one" });
  next("card.released", { card_id: "one" });
  expect(state.tiles).toHaveLength(1);
  expect(state.tiles[0]?.stamps).toEqual(["Has your photo"]);
  expect(state.tiles[0]?.released).toBe(true);
  next("card.made", { card_id: "two", helper: "b" });
  state = advance(state, "takeback");
  expect(state.screen).toBe("takeback");
  next("download.cut", { helper: "a" });
  next("fetch.denied", { helper: "b" });
  expect(state.tiles[1]?.stamps).toEqual(["Has your photo"]);
  next("regrant.refused", { helper: "a" });
  next("card.rebuilt", { card_id: "one" });
  next("card.not_rebuilt", { card_id: "two" });
  expect(state.tiles[0]?.stamps).toEqual(["Stopped by OpenShell", "Refused", "Rebuilt"]);
  expect(state.tiles[1]?.stamps).toEqual(["Not rebuilt yet"]);
  expect(advance(state, "receipt")).toBe(state);
  next("receipt.ready");
  expect(advance(state, "receipt").screen).toBe("receipt");
  expect(initial.tiles).toEqual([]);
});

test("ignore stale and future sequence numbers", () => {
  for (const seq of [0, 2]) {
    expect(receive(initial, { seq, name: "receipt.ready", data: {}, time: new Date().toISOString() }))
      .toBe(initial);
  }
});
