import type { WorkshopEvent } from "../api/events";

const stamps = {
  "card.made": "Has your photo",
  "card.released": "Has your photo",
  "card.rebuilt": "Rebuilt",
  "card.not_rebuilt": "Not rebuilt yet",
  "download.cut": "Stopped by OpenShell",
  "regrant.refused": "Refused",
} as const;
export type Stamp = typeof stamps[keyof typeof stamps];
export type Tile = { id: string; helper?: string; released: boolean; stamps: Stamp[] };
export type State = {
  screen: "draw" | "upload" | "cards" | "takeback" | "receipt";
  after: number;
  tiles: Tile[];
  ready: boolean;
};

export const initial: State = { screen: "draw", after: 0, tiles: [], ready: false };

export function advance(state: State, action: "upload" | "grant" | "takeback" | "receipt"): State {
  if (action === "upload" && state.screen === "draw") return { ...state, screen: "upload" };
  if (action === "grant" && state.screen === "upload") return { ...state, screen: "cards" };
  if (action === "takeback" && state.screen === "cards") return { ...state, screen: "takeback" };
  if (action === "receipt" && state.ready) return { ...state, screen: "receipt" };
  return state;
}

function update(tile: Tile, name: WorkshopEvent["name"], helper?: string): Tile {
  const result = { ...tile, helper: helper ?? tile.helper, released: tile.released || name === "card.released" };
  if (!Object.hasOwn(stamps, name)) return result;
  const stamp = stamps[name as keyof typeof stamps];
  if (tile.stamps.includes(stamp)) return result;
  // Keep the helper's actions when the photo status changes.
  const actions = tile.stamps.filter(s => s === "Stopped by OpenShell" || s === "Refused");
  const prior = stamp === "Stopped by OpenShell" || stamp === "Refused" ? tile.stamps : actions;
  return { ...result, stamps: [...prior, stamp] };
}

export function receive(state: State, { seq, data, name }: WorkshopEvent): State {
  if (seq !== state.after + 1) return state;
  const next = { ...state, after: seq };
  if (name === "takeback.committed") return advance(next, "takeback");
  if (name === "receipt.ready") return { ...next, ready: true };

  const card = data.card_id ?? data.card;
  const source = data.helper_id ?? data.helper;
  const helper = typeof source === "string" ? source : undefined;
  const id = typeof card === "string" && /^[A-Za-z0-9_-]{1,64}$/.test(card) ? card : undefined;
  if (id && !state.tiles.some(t => t.id === id)) {
    const tile = update({ id, released: false, stamps: [] }, name, helper);
    return { ...next, tiles: [...state.tiles, tile] };
  }
  if (!id && !helper) return next;
  next.tiles = state.tiles.map(tile =>
    (id ? tile.id === id : tile.helper === helper) ? update(tile, name, helper) : tile);
  return next;
}
