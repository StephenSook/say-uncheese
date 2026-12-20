import type { WorkshopEvent } from "../api/events";

const actions = {
  "download.cut": "Stopped by OpenShell",
  "regrant.refused": "Refused",
  "download.not_cut": "Not stopped",
  "regrant.allowed": "Not refused",
  "fetch.not_denied": "Not blocked",
  "fetch.could_not_check": "Couldn't check",
  "regrant.could_not_check": "Couldn't check",
} as const;
type Action = typeof actions[keyof typeof actions];
export type Stamp = Action | "Has your photo" | "Not made" | "Rebuilt" | "Not rebuilt yet";
export type Tile = {
  id: string;
  original?: { id: string; picture: boolean };
  helper?: string;
  picture: boolean;
  released: boolean;
  stamps: Stamp[];
};
export type State = {
  screen: "draw" | "upload" | "cards" | "takeback" | "receipt";
  after: number;
  tiles: Tile[];
  committed: boolean;
  ready: boolean;
  status?: string;
  pending?: { request: string; helper: string; expiresAt: number }[];
};

export const initial: State = { screen: "draw", after: 0, tiles: [], committed: false, ready: false };

export function advance(state: State, action: "upload" | "grant" | "takeback" | "receipt"): State {
  if (action === "upload" && state.screen === "draw") return { ...state, screen: "upload" };
  if (action === "grant" && state.screen === "upload") return { ...state, screen: "cards" };
  if (action === "takeback" && state.screen === "cards") return { ...state, screen: "takeback" };
  if (action === "receipt" && state.ready) return { ...state, screen: "receipt" };
  return state;
}

function add(tile: Tile, stamp: Stamp): Tile {
  return tile.stamps.includes(stamp) ? tile : { ...tile, stamps: [...tile.stamps, stamp] };
}

export function receive(state: State, { seq, data, name }: WorkshopEvent): State {
  if (seq !== state.after + 1) return state;
  const next = { ...state, after: seq };
  if (name === "takeback.committed") return advance({ ...next, committed: true }, "takeback");
  if (name === "receipt.ready") {
    const status = typeof data.status === "string" ? data.status : "incomplete";
    return { ...next, ready: true, status };
  }

  const { card, helper, replaces, request } = data;
  if (name === "access.requested") {
    const pending = state.pending ?? [];
    if (typeof request === "string" && /^[A-Za-z0-9_-]{8,64}$/.test(request) &&
        typeof helper === "string" && !pending.some(p => p.request === request)) {
      // The event has no deadline. Mirror the workshop config from arrival.
      const seconds = Number(import.meta.env.VITE_SAY_UNCHEESE_APPROVAL_TIMEOUT);
      const windowMs = (Number.isFinite(seconds) && seconds > 0 ? seconds : 120) * 1000;
      next.pending = [...pending, { request, helper, expiresAt: Date.now() + windowMs }];
    }
    return next;
  }
  if (name === "grant.loaded") {
    next.pending = state.pending?.filter(p => p.request !== request);
    return next;
  }
  const firstFact = state.status !== undefined && (name === "policy.loaded" || name === "card.none_unsent" ||
    name.startsWith("download.") || name.startsWith("fetch.") || name.startsWith("regrant."));
  if (firstFact || (name === "policy.loaded" && state.committed)) {
    // A new attempt clears all helpers. A later policy clears just its own helper.
    next.ready = false;
    next.status = undefined;
    const facts: string[] = Object.values(actions);
    next.tiles = state.tiles.map(tile => !firstFact && tile.helper !== helper ? tile
      : { ...tile, stamps: tile.stamps.filter(s => !facts.includes(s)) });
  }
  if (Object.hasOwn(actions, name)) {
    const stamp = actions[name as keyof typeof actions];
    if (!state.committed || typeof helper !== "string") return next;
    const mine = next.tiles.filter(t => t.helper === helper && !t.released);
    // A helper works on one card at a time. If its last card failed, the download belongs to that card.
    const last = mine.filter(t => t.stamps.includes("Not made") || t.stamps.includes("Has your photo")).at(-1);
    const stopped = name.startsWith("download.") && last?.stamps.includes("Not made") ? last : undefined;
    // A finished card had its whole picture, so a stopped download is never its own.
    const whole = (tile: Tile) => name === "download.cut" && tile.stamps.includes("Has your photo");
    next.tiles = next.tiles.map(tile =>
      (stopped ? tile === stopped : mine.includes(tile) && tile.picture && !whole(tile))
        ? add(tile, stamp) : tile);
    return next;
  }

  if (typeof card !== "string" || !/^c[1-9]\d*$/.test(card)) return next;
  if (name === "card.made" || name === "card.failed") {
    next.pending = state.pending?.filter(p => p.helper !== helper);
  }
  const current = state.tiles.find(t => t.id === card || t.original?.id === card);
  if (name === "card.rebuilt" || name === "card.not_rebuilt") {
    const rebuilt = name === "card.rebuilt";
    if (rebuilt && current) return next;
    next.tiles = state.tiles.map(tile => {
      // The newest result wins, and it names the first card.
      const { original = { id: tile.id, picture: tile.picture }, ...rest } = tile;
      if (tile.released || original.id !== (replaces ?? card)) return tile;
      const old: Stamp[] = ["Has your photo", "Not made", "Rebuilt", "Not rebuilt yet"];
      const stamps = tile.stamps.filter(s => !old.includes(s));
      if (!rebuilt) return { ...rest, ...original, stamps: [...stamps, "Not rebuilt yet"] };
      return { ...rest, original, id: card, picture: false, stamps: [...stamps, "Rebuilt"] };
    });
    return next;
  }
  if (name !== "card.queued" && name !== "card.made" &&
      name !== "card.failed" && name !== "card.released") return next;
  const tile: Tile = current ?? {
    id: card, helper: typeof helper === "string" ? helper : undefined,
    picture: name !== "card.queued" || data.picture === true, released: false, stamps: [],
  };
  let result = tile;
  if (name === "card.failed" && !tile.released && !tile.original) {
    result = { ...tile, picture: false, stamps: ["Not made"] };
  } else if (name === "card.released") {
    const { id, picture } = tile.original ?? tile;
    result = { id, picture, helper: tile.helper, released: true, stamps: picture ? ["Has your photo"] : [] };
  } else if (name === "card.made" && tile.picture) {
    result = add(tile, "Has your photo");
  }
  next.tiles = current ? state.tiles.map(t => t === current ? result : t) : [...state.tiles, result];
  return next;
}
