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
  const wall = cards(panel, { takeBack: vi.fn(), retry: vi.fn(), open: vi.fn() });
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
