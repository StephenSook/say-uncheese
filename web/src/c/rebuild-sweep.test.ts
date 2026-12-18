import { expect, test, vi } from "vitest";
import { durations as d } from "../base/tokens.gen";
import { createSweeper } from "./rebuild-sweep";
import { event, media } from "./test-support";

function setup(reduce = false) {
  const motion = media(reduce);
  const tile = document.createElement("div");
  const swap = vi.fn((_id: string) => {});
  const get = vi.fn((_id: string) => ({ tile, swap, color: "greenPine" as const }));
  const sweeper = createSweeper(get);
  const send = (id: string) => sweeper.onEvent(event("card.rebuilt", { replaces: id, card: id + "-new" }));
  return { motion, tile, get, swap, send, ...sweeper };
}

test("swap once under full cover, then hold and reveal", () => {
  const s = setup();
  s.onEvent(event("card.not_rebuilt", { replaces: "a", card: "a-new" }));
  s.onEvent(event("card.rebuilt", { card: "a-new" }));
  expect(s.get).not.toHaveBeenCalled();
  s.send("a");
  s.send("a");
  expect(s.get).toHaveBeenCalledWith("a");
  expect(s.tile.querySelector("svg path")).toBeTruthy();
  expect(s.tile.querySelector("svg")!.style.fill).toBe("var(--c-green-pine)");
  s.swap.mockImplementation(() => {
    expect(s.tile.querySelector(".covered")).toBeTruthy();
    s.tile.replaceChildren();
  });
  vi.advanceTimersByTime(d.rebuildWave - 1);
  expect(s.swap).not.toHaveBeenCalled();
  vi.advanceTimersByTime(1);
  expect(s.swap).toHaveBeenCalledWith("a-new");
  vi.advanceTimersByTime(d.rebuildHold);
  expect(s.tile.querySelector(".revealing")).toBeTruthy();
  vi.advanceTimersByTime(d.rebuildReveal);
  expect(s.tile.childElementCount).toBe(0);
  expect(s.swap).toHaveBeenCalledOnce();
  s.destroy();
});

test("space starts and cancel queued and active work on destroy", () => {
  const s = setup();
  s.send("a");
  vi.advanceTimersByTime(1);
  s.send("b");
  s.send("c");
  vi.advanceTimersByTime(d.rebuildStagger - 2);
  expect(s.get).toHaveBeenCalledTimes(1);
  vi.advanceTimersByTime(1);
  expect(s.get).toHaveBeenCalledTimes(2);
  s.destroy();
  s.send("d");
  expect(s.tile.childElementCount).toBe(0);
  expect(s.swap).not.toHaveBeenCalled();
});

test.each([true, false])("reduced motion swaps immediately without replay, initial %s", reduce => {
  const s = setup(reduce);
  s.send("a");
  s.send("b");
  s.motion.set(true);
  expect(s.swap.mock.calls).toEqual([["a-new"], ["b-new"]]);
  expect(s.tile.querySelector("svg")).toBeNull();
  expect(s.tile.textContent).toContain("Rebuilt");
  s.destroy();
  expect(s.tile.childElementCount).toBe(0);
});

test("never sweep a card that was already sent, before or after its rebuild event", () => {
  const s = setup();
  s.onEvent(event("card.released", { card: "a" }));
  s.send("a");
  expect(s.get).not.toHaveBeenCalled();
  s.destroy();
});

test("skip a rebuild for a card the wall does not know", () => {
  media();
  const get = vi.fn((_id: string) => undefined);
  const sweeper = createSweeper(get);
  sweeper.onEvent(event("card.rebuilt", { replaces: "ghost", card: "ghost-new" }));
  expect(get).toHaveBeenCalledWith("ghost");
  sweeper.destroy();
});
