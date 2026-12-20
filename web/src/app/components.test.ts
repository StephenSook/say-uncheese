import { expect, test, vi } from "vitest";
import { createCardWall } from "../c/card-wall";
import { createHoldButton } from "../c/hold-button";
import { createReceipt } from "../c/receipt";
import { event, media } from "../c/test-support";
import { words } from "../c/words";
import { advance, initial, receive } from "../plain/flow";
import type { WorkshopEvent } from "../api/events";
import { cards } from "./cards";

test.each(["release", "rebuild"])("show Not made without effects until a later %s and ignore late failures", outcome => {
  media();
  const panel = document.createElement("div");
  const wall = cards(panel, { takeBack: vi.fn(), retry: vi.fn(), open: vi.fn(), load: vi.fn(async () => new Blob()) });
  const history: WorkshopEvent[] = [];
  let state = advance(advance(initial, "upload"), "grant");
  const fields = { card: "c1", helper: "helper-1" };
  function send(name: WorkshopEvent["name"], data: WorkshopEvent["data"]) {
    const next = event(name, data, history.length + 1);
    history.push(next);
    state = receive(state, next);
    wall.show(state, history, next);
  }
  try {
    send("card.queued", { ...fields, picture: true, template: "foil-v1" });
    const tile = panel.querySelector<HTMLElement>("[data-card=c1]")!;
    expect(tile.dataset.state).toBe("queued");
    send("card.failed", fields);
    expect(tile.dataset.state).toBe("not_made");
    const label = tile.querySelector('[data-stamp="Not made"]');
    expect(label?.textContent).toBe("Not made");
    expect(tile.textContent).not.toContain("Queued");
    expect(tile.querySelector(".sticker,.peeling,.rebuild-cover,button")).toBeNull();
    if (outcome === "release") {
      send("card.released", { card: "c1", recipient: "mock-recipient" });
    } else {
      send("takeback.committed", { revision: 2 });
      expect(tile.querySelector(".peeling,.rebuild-cover")).toBeNull();
      // The same label stays, so no screen reader hears it twice.
      expect(tile.querySelector('[data-stamp="Not made"]')).toBe(label);
      send("card.rebuilt", { card: "c2", replaces: "c1" });
    }
    const final = outcome === "release" ? "sent" : "rebuilt";
    expect(tile.dataset.state).toBe(final);
    expect(tile.textContent).not.toContain("Not made");
    send("card.failed", fields);
    expect(tile.dataset.state).toBe(final);
    expect(tile.textContent).not.toContain("Not made");
    expect(panel.querySelectorAll("li")).toHaveLength(1);
  } finally {
    wall.destroy();
  }
});

test("the workshop can name the hold action without losing the progress ring", () => {
  media(true);
  const button = document.createElement("button");
  const hold = createHoldButton(button, { label: words.hold.guide, onConfirm: vi.fn() });
  expect(button.querySelector("rect")).toBeTruthy();
  expect(button.textContent).toBe("Hold to take it back");
  hold.destroy();
});

test("show the compact ledger totals without guessing missing checks", () => {
  media(true);
  const root = document.createElement("div");
  const receipt = createReceipt(root, { totals: { rebuilt: 2, already_sent: 1 } });
  const rows = root.querySelectorAll(".card-receipt p");
  expect(Array.from(rows, row => row.textContent)).toEqual(["rebuilt 2", "already sent (demo) 1"]);
  expect(root.querySelector("button, [role=alert]")).toBeNull();
  receipt.destroy();
  expect(root.children).toHaveLength(0);
});

test("paint a saved wall once without replaying the peel or sweep", () => {
  media();
  const root = document.createElement("div");
  const wall = createCardWall(root, { onRetry: vi.fn(), art: () => document.createElement("svg") });
  try {
    wall.show([{
      id: "c1", current: "c4", state: "rebuilt", helper: "printer", template: "foil",
      picture: true, photo: true, sticker: "peeled", stamps: ["rebuilt"],
    }]);
    expect(root.querySelector('[data-card=c4] .card-face svg')).toBeTruthy();
    expect(root.querySelector('[data-stamp="Rebuilt"] svg')).toBeTruthy();
    expect(root.querySelector(".placing,.peeling,.landing,.rebuild-cover")).toBeNull();
  } finally {
    wall.destroy();
  }
});

const tile = { id: "c2", current: "c2", helper: "helper-1", template: "foil-v1", picture: true, photo: true } as const;

async function released(load: (card: string) => Promise<Blob>) {
  vi.useFakeTimers();
  media();
  let made = 0;
  vi.spyOn(URL, "createObjectURL").mockImplementation(() => "blob:" + ++made);
  const revoke = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
  const images: HTMLImageElement[] = [];
  vi.stubGlobal("Image", class { constructor() { return images[images.push(document.createElement("img")) - 1]!; } });
  const root = document.createElement("div");
  const wall = createCardWall(root, { onRetry: vi.fn(), load, art: name => {
    const drawing = document.createElement("i");
    drawing.dataset.drawn = name;
    return drawing;
  } });
  const settle = async () => {
    await vi.advanceTimersByTimeAsync(0);
    images.at(-1)?.dispatchEvent(new Event("load"));
  };
  return { root, wall, revoke, settle, end() {
    wall.destroy();
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  } };
}

test("draw a card that is not released, and show the real one only after its tile is swapped", async () => {
  const load = vi.fn(async () => new Blob());
  const { root, wall, revoke, settle, end } = await released(load);
  try {
    wall.show([{ ...tile, state: "made", sticker: "placed", stamps: ["photo"] }]);
    await settle();
    expect(load).not.toHaveBeenCalled();
    expect(root.querySelector("[data-drawn='foil-v1']")).toBeTruthy();
    wall.show([{ ...tile, current: "c9", photo: false, state: "rebuilt", sticker: "peeled", stamps: ["rebuilt"] }],
      event("card.rebuilt", { card: "c9", replaces: "c2" }, 1));
    await settle();
    expect(load.mock.calls).toEqual([["c9"]]);
    // The sweep has not covered the old drawing yet.
    expect(root.querySelector("[data-card=c2] img")).toBeNull();
    await vi.runAllTimersAsync();
    const link = root.querySelector<HTMLAnchorElement>("[data-card=c9] .has-card a")!;
    expect(link.getAttribute("aria-label")).toBe("Open card 1");
    expect(link.querySelector("img")?.src).toBe("blob:1");
    expect(root.querySelector("[data-drawn]")).toBeNull();
    expect(revoke).not.toHaveBeenCalled();
    wall.destroy();
    expect(revoke.mock.calls).toEqual([["blob:1"]]);
  } finally {
    end();
  }
});

test("keep the drawing when a download fails, try twice more, then stop", async () => {
  const load = vi.fn(async () => { throw new Error("offline"); });
  const { root, wall, end } = await released(load);
  try {
    wall.show([{ ...tile, state: "sent", sticker: "kept", stamps: ["photo", "sent"] }]);
    await vi.advanceTimersByTimeAsync(60_000);
    expect(load).toHaveBeenCalledTimes(3);
    expect(root.querySelector("[data-drawn]")).toBeTruthy();
    expect(root.querySelector("img, .has-card")).toBeNull();
  } finally {
    end();
  }
});
