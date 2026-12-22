import type { WorkshopEvent } from "../api/events";
import type { Receipt } from "../api/client";
import { createCardWall, wallChecks, wallState, type WallTile } from "../c/card-wall";
import { createHoldButton } from "../c/hold-button";
import { reducedMotion } from "../c/motion";
import { stickerPlan } from "../c/sticker";
import { words } from "../c/words";
import type { State } from "../plain/flow";
import { art, cardDrawing, helperArt } from "./art";

function tilesFor(state: State, events: WorkshopEvent[]): WallTile[] {
  const { tiles, helpers } = wallState(events);
  const plan = stickerPlan(events);
  return state.tiles.map(({ id: current, original, helper, stamps, released, picture }) => {
    // Keep the view and its sticker keyed to the slot while the card changes.
    const id = original?.id ?? current;
    const version = tiles.find(tile => tile.id === id);
    const rebuilt = stamps.includes(words.stamp.rebuilt);
    const failed = stamps.includes(words.stamp.not_rebuilt);
    const checks = version?.stamps ?? wallChecks(helpers.get(helper ?? ""), rebuilt || failed)
      .filter(s => s !== "cut" || stamps.includes(words.stamp.cut));
    // After a take-back, no helper makes a card that was still waiting.
    const waiting = version?.picture && (version.state === "queued" || version.state === "fetching");
    if (stamps.includes(words.wall.not_made) || (state.committed && waiting && !released)) {
      const stopped = checks.includes("cut") || checks.includes("not_cut");
      return {
        id, current, helper: helper ?? "", template: version?.template ?? "", state: stopped ? "queued" : "not_made",
        picture: false, photo: false, sticker: "none", stamps: checks,
      };
    }
    const sticker = plan.get(id) ?? "none";
    const photo = sticker === "placed" || sticker === "kept";
    const labels: WallTile["stamps"] = photo ? ["photo"] : [];
    if (version) {
      if (released) labels.push("sent");
      else if (version.picture) labels.push(...version.stamps);
      return { ...version, photo, sticker, stamps: labels };
    }

    // The flow can still show a card without a queue event.
    const reason = failed && events.filter(({ name, data }) =>
      name === "card.not_rebuilt" && (data.replaces ?? data.card) === id).at(-1)?.data.reason;
    const fetching = events.some(e => e.name === "card.fetching" && e.data.card === id);
    if (released) labels.push("sent");
    else if (original?.picture ?? picture) labels.push(...checks);
    if (rebuilt) labels.push("rebuilt");
    if (failed) labels.push("not_rebuilt");
    return {
      id, current,
      helper: helper ?? "", template: "", picture: original?.picture ?? picture, photo, sticker, stamps: labels,
      reason: typeof reason === "string" ? reason.replaceAll("_", " ") : undefined,
      state: released ? "sent" : rebuilt ? "rebuilt" : failed ? "not_rebuilt" :
        stamps.includes(words.wall.photo) ? "made" : fetching ? "fetching" : "queued",
    };
  });
}

type Actions = {
  takeBack(): void; retry(): void; open(): void; load(card: string): Promise<Blob>;
  receipt?(): Promise<Receipt>;
};
/** The wall and its controls. `stuck` offers another try when a take-back ended without a receipt. */
export function cards(panel: HTMLElement, actions: Actions) {
  const wall = createCardWall(panel, {
    art: (template, item) => item ? art(item) : cardDrawing(template),
    helperArt,
    load: actions.load, receipt: actions.receipt, onRetry: actions.retry,
  });
  const row = document.createElement("div");
  row.className = "actions";
  const count = document.createElement("output");
  count.setAttribute("aria-live", "polite");
  const hold = document.createElement("button");
  const handle = createHoldButton(hold, { label: words.hold.guide, onConfirm: actions.takeBack });
  const open = document.createElement("button");
  open.type = "button";
  open.textContent = words.receipt.open;
  open.onclick = actions.open;
  const again = document.createElement("button");
  again.type = "button";
  again.textContent = words.common.retry;
  again.onclick = actions.retry;
  panel.append(count, row);

  return {
    hold,
    awaitGrant() {
      row.replaceChildren();
      count.textContent = "";
    },
    failedStart() {
      if (count.textContent !== words.receipt.incomplete) count.textContent = words.receipt.incomplete;
    },
    show(state: State, events: WorkshopEvent[], event?: WorkshopEvent, stuck = false) {
      if (state.screen !== "takeback" && !state.ready && !state.tiles.length) {
        if (!row.contains(hold)) row.replaceChildren(hold);
        if (!count.textContent) count.textContent = words.draw.making;
        return;
      }
      const tiles = tilesFor(state, events);
      if (reducedMotion()?.matches) {
        for (const tile of tiles) if (tile.sticker === "peeled") tile.sticker = "none";
      }
      wall.show(tiles, event, state.status);
      for (const [index, item] of panel.querySelectorAll<HTMLElement>(".card-wall li").entries()) {
        if (item.dataset.state === "not_rebuilt") {
          // The shared wall leaves the reason beside Retry empty when stickers are enabled.
          const reason = item.querySelector(".card-stamps + div");
          const why = tiles[index]?.reason ?? "";
          // The stamp already says that it failed.
          if (reason) reason.textContent = why === "failed" ? "" : why;
        }
      }
      const rebuilt = tiles.filter(tile => tile.state === "rebuilt").length;
      if (state.screen !== "cards" || count.textContent !== words.receipt.incomplete) {
        count.textContent = rebuilt ? words.stamp.rebuilt + " " + rebuilt : "";
      }
      if (state.ready || state.screen === "takeback") {
        if (row.contains(hold)) handle.destroy();
        const next = state.ready ? open : stuck ? again : undefined;
        if (next?.parentNode !== row) row.replaceChildren(...next ? [next] : []);
        if (!next) row.replaceChildren();
      } else if (!row.contains(hold)) row.replaceChildren(hold);
    },
    destroy() {
      handle.destroy();
      open.onclick = again.onclick = null;
      wall.destroy();
    },
  };
}
