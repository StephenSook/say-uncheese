import type { WorkshopEvent } from "../api/events";
import { createCardWall, wallState, type WallTile } from "../c/card-wall";
import { createHoldButton } from "../c/hold-button";
import { reducedMotion } from "../c/motion";
import { stickerPlan } from "../c/sticker";
import { words } from "../c/words";
import type { State } from "../plain/flow";
import { art } from "./art";

// The flow tracks original cards. The wall also needs the new version for
// the swap under cover, so keep the original event in its history.
export function forFlow(event: WorkshopEvent): WorkshopEvent {
  const { name, data } = event;
  if ((name === "card.rebuilt" || name === "card.not_rebuilt") && typeof data.replaces === "string") {
    return { ...event, data: { ...data, card_id: data.replaces } };
  }
  return event;
}

function tilesFor(state: State, events: WorkshopEvent[]): WallTile[] {
  const { tiles } = wallState(events);
  const plan = stickerPlan(events);
  return state.tiles.map(({ id, helper, stamps, released }) => {
    const version = tiles.find(tile => tile.id === id);
    if (version) {
      const sticker = plan.get(id) ?? "none";
      const photo = sticker === "placed" || sticker === "kept";
      return { ...version, sticker, stamps: photo ? ["photo", ...version.stamps] : version.stamps };
    }

    // Without picture metadata a release grants a download, even for a card
    // later rebuilt in place. Wait for that card's own outcome before peeling.
    const own = events.filter(e => (e.data.card_id ?? e.data.card) === id);
    const picture = own.find(e => e.name === "card.queued")?.data.picture;
    const made = stamps.includes(words.wall.photo);
    const sent = released && (picture !== undefined || state.ready && made);
    const rebuilt = !sent && picture !== false && stamps.includes(words.stamp.rebuilt);
    const failed = !sent && picture !== false && stamps.includes(words.stamp.not_rebuilt);
    const reason = failed && events.filter(({ name, data }) =>
      name === "card.not_rebuilt" && (data.replaces ?? data.card_id ?? data.card) === id).at(-1)?.data.reason;
    const fetching = own.some(e => e.name === "card.fetching");
    const replacement = events.find(e => e.name === "card.rebuilt" && e.data.replaces === id)?.data;
    const current = replacement?.card_id ?? replacement?.card;
    const sticker = picture !== undefined ? plan.get(id) ?? "none" :
      made ? "placed" : rebuilt || failed ? "peeled" : "none";
    const photo = sticker === "placed" || sticker === "kept";
    const labels: WallTile["stamps"] = [];
    if (stamps.includes(words.stamp.cut)) labels.push("cut");
    if (stamps.includes(words.stamp.refused)) labels.push("refused");
    if (photo) labels.push("photo");
    if (sent) labels.push("sent");
    if (rebuilt) labels.push("rebuilt");
    if (failed) labels.push("not_rebuilt");
    return {
      id, current: rebuilt && typeof current === "string" ? current : id,
      helper: helper ?? id, template: "", picture: picture !== false, photo, sticker, stamps: labels,
      reason: typeof reason === "string" ? reason.replaceAll("_", " ") : undefined,
      state: sent ? "sent" : rebuilt ? "rebuilt" : failed ? "not_rebuilt" :
        made ? "made" : fetching ? "fetching" : "queued",
    };
  });
}

type Actions = { takeBack(): void; retry(): void; open(): void };
export function cards(panel: HTMLElement, actions: Actions) {
  const wall = createCardWall(panel, {
    art: rebuilt => art(rebuilt ? "filler" : "face"), onRetry: actions.retry,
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
  panel.append(count, row);

  return {
    hold,
    show(state: State, events: WorkshopEvent[], event?: WorkshopEvent) {
      if (!state.ready && !state.tiles.length) {
        if (!count.textContent) count.textContent = words.draw.making;
        return;
      }
      const tiles = tilesFor(state, events);
      if (reducedMotion()?.matches) {
        for (const tile of tiles) if (tile.sticker === "peeled") tile.sticker = "none";
      }
      if (event?.name === "card.rebuilt" && !event.data.replaces) {
        const id = event.data.card_id ?? event.data.card;
        event = { ...event, data: { ...event.data, replaces: id } };
      }
      wall.show(tiles, event);
      // The shared wall leaves the reason beside Retry empty when stickers are enabled.
      for (const item of panel.querySelectorAll<HTMLElement>(".card-wall li[data-state=not_rebuilt]")) {
        const reason = item.querySelector(".card-stamps + div");
        if (reason) reason.textContent = tiles.find(tile => tile.id === item.dataset.card)?.reason ?? "";
      }
      const rebuilt = tiles.filter(tile => tile.state === "rebuilt").length;
      count.textContent = rebuilt ? words.stamp.rebuilt + " " + rebuilt : "";
      if (state.ready || state.screen === "takeback") {
        if (row.contains(hold)) handle.destroy();
        if (state.ready) row.replaceChildren(open);
        else row.replaceChildren();
      } else if (!row.contains(hold)) row.replaceChildren(hold);
    },
    destroy() {
      handle.destroy();
      open.onclick = null;
      wall.destroy();
    },
  };
}
