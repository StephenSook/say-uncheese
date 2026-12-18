import { expect, test, vi } from "vitest";
import { createCardWall } from "../c/card-wall";
import { createHoldButton } from "../c/hold-button";
import { createReceipt } from "../c/receipt";
import { media } from "../c/test-support";
import { words } from "../c/words";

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
  expect(Array.from(rows, row => row.textContent)).toEqual(["rebuilt 2", "already sent 1"]);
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
