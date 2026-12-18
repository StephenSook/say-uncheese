import { expect, test, vi } from "vitest";
import { durations as d, reduced } from "../base/tokens.gen";
import { createStickerLayer, staggered, stickerPlan } from "./sticker";
import { event, media } from "./test-support";

const queued = event("card.queued", { card: "a", picture: true }, 1);
const made = event("card.made", { card: "a" }, 2);
const back = event("takeback.committed", {}, 3);
const sent = event("card.released", { card: "a" }, 4);

test("use sequence order, ignore unknown cards, repeats and non-photo cards", () => {
  expect(stickerPlan([queued]).get("a")).toBe("none");
  expect(stickerPlan([made, queued, made]).get("a")).toBe("placed");
  expect(stickerPlan([back, made, queued, made, back]).get("a")).toBe("peeled");
  expect(stickerPlan([made, sent]).size).toBe(0);
  const plain = event("card.queued", { card_id: "b", picture: false }, 1);
  expect(stickerPlan([plain, event("card.made", { card_id: "b" }, 2)]).get("b")).toBe("none");
});

test("sent cards stay kept on either side of take-back, never peel", () => {
  media();
  const tile = document.createElement("div");
  const layer = createStickerLayer(tile);
  const peel = vi.spyOn(layer, "peel");
  for (const end of [[sent, { ...back, seq: 5 }], [back, sent]]) {
    const state = stickerPlan([queued, made, ...end]).get("a");
    expect(state).toBe("kept");
    layer.apply(state!);
  }
  expect(peel).not.toHaveBeenCalled();
  expect(tile.querySelector(".sticker")).toBeTruthy();
  layer.destroy();
});

test("a late release cancels an active peel and any delayed peel request", () => {
  media();
  const tile = document.createElement("div");
  const layer = createStickerLayer(tile);
  layer.apply("placed");
  layer.apply("peeled");
  expect(tile.querySelector(".peeling")).toBeTruthy();
  layer.apply("kept");
  layer.peel();
  vi.advanceTimersByTime(d.peelOff);
  expect(tile.querySelector(".sticker")).toBeTruthy();
  expect(tile.textContent).toBe("");
  layer.destroy();
});

test("place and peel only on request, cancel an active peel on destroy", () => {
  const motion = media();
  const tile = document.createElement("div");
  const layer = createStickerLayer(tile);
  layer.place();
  expect(tile.querySelector(".sticker-fold")).toBeTruthy();
  layer.peel();
  vi.advanceTimersByTime(d.peelOff - 1);
  expect(tile.querySelector(".peeling")).toBeTruthy();
  vi.advanceTimersByTime(1);
  expect(tile.childElementCount).toBe(0);
  layer.place();
  motion.set(true);
  expect(tile.querySelector(".placing")).toBeNull();
  layer.peel();
  layer.destroy();
  expect(tile.childElementCount).toBe(0);
});

test("reduced peel fades then leaves a label", () => {
  media(true);
  const tile = document.createElement("div");
  const layer = createStickerLayer(tile);
  layer.place();
  expect(tile.querySelector(".placing")).toBeNull();
  layer.peel();
  vi.advanceTimersByTime(reduced.peelOff - 1);
  expect(tile.querySelector(".sticker")).toBeTruthy();
  vi.advanceTimersByTime(1);
  expect(tile.querySelector(".sticker")).toBeNull();
  expect(tile.textContent).toBe("Taken back");
  layer.destroy();
  expect(tile.childElementCount).toBe(0);
});

test("cancel a stagger or finish immediately on a live change", () => {
  const motion = media();
  const fn = vi.fn();
  const cancel = staggered([1, 2, 3], d.stickerStagger, fn);
  vi.advanceTimersByTime(d.stickerStagger);
  cancel();
  vi.runAllTimers();
  expect(fn.mock.calls).toEqual([[1], [2]]);
  staggered([4, 5], d.peelStagger, fn);
  motion.set(true);
  expect(fn.mock.calls.slice(-2)).toEqual([[4], [5]]);
});

test("a photo card made after the take-back never gets a sticker", () => {
  const late = { ...made, seq: 5 };
  expect(stickerPlan([queued, back, late]).get("a")).toBe("none");
  expect(stickerPlan([queued, back, late, { ...sent, seq: 6 }]).get("a")).toBe("none");
});
