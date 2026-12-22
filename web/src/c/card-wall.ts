import type { Receipt } from "../api/client";
import type { WorkshopEvent } from "../api/events";
import { checkControl } from "../check/control";
import { reducedMotion } from "./motion";
import { createSweeper } from "./rebuild-sweep";
import { createStickerLayer } from "./sticker";
import { createStamp, type Verdict } from "./verdict-stamp";
import { words } from "./words";
import "./card-wall.css";

// The wire can report helper failures before the generated event enum catches up.
type WallEvent = Omit<WorkshopEvent, "name"> & { name: string };
const facts = new Map<string, Verdict>([
  ["download.cut", "cut"], ["download.not_cut", "not_cut"], ["download.none_open", "none_open"],
  ["fetch.denied", "denied"], ["fetch.not_denied", "not_denied"],
  ["regrant.refused", "refused"], ["regrant.allowed", "allowed"],
  ["fetch.could_not_check", "unchecked"], ["regrant.could_not_check", "unchecked"],
]);

const plain = { "envelope-v1": "envelope", "tag-v1": "tag" } as const;
export type PlainItem = typeof plain[keyof typeof plain];
/** The name of an item that never uses the picture. */
export function plainItem(template: unknown): PlainItem | undefined {
  if (typeof template === "string" && Object.hasOwn(plain, template)) return plain[template as keyof typeof plain];
}

type Tile = {
  id: string; current: string; helper: string; template: string; picture: boolean;
  state: "queued" | "fetching" | "made" | "sent" | "rebuilt" | "not_rebuilt";
  photo: boolean; stamps: Verdict[]; reason?: string; failedVersion?: string;
};

function validID(id: unknown): id is string {
  return typeof id === "string" && /^c[1-9]\d*$/.test(id) && Number.isSafeInteger(Number(id.slice(1)));
}

function reconcile(tiles: Tile[], receipt: Receipt, versions: Map<string, Tile>) {
  if (!Array.isArray(receipt.cards)) return;
  const states = new Map<string, string>();
  for (const card of receipt.cards) {
    const id = card?.card ?? card?.card_id;
    if (!validID(id) || states.has(id) || typeof card.state !== "string") return;
    states.set(id, card.state);
  }
  const rows = receipt.rows ?? [];
  if (!Array.isArray(rows)) return;
  const ids = new Set<number>();
  const replacements = new Map<string, string>();
  for (const row of rows) {
    if (!row) return;
    const { old_version_id: old, replacement_version_id: next } = row;
    for (const id of [old, next]) {
      if (!Number.isSafeInteger(id) || id <= 0 || ids.has(id)) return;
      ids.add(id);
    }
    replacements.set("c" + old, "c" + next);
  }
  for (const tile of tiles) {
    if (!tile.picture || tile.state === "sent") continue;
    const next = replacements.get(tile.id) ?? tile.failedVersion;
    if (!next || versions.has(next) || (states.get(next) ?? states.get(tile.id)) !== "rebuilt") continue;
    tile.current = next;
    tile.state = "rebuilt";
    versions.set(next, tile);
    delete tile.reason;
    delete tile.failedVersion;
  }
}

export function wallChecks(row: ReadonlyMap<string, Verdict> | undefined, final: boolean) {
  const checks = [...new Set(row?.values())];
  const routine = (s: Verdict) => s === "denied" || s === "refused";
  const latest = final ? undefined : checks.filter(routine).at(-1);
  return checks.filter(s => s !== "none_open" && (!routine(s) || s === latest));
}

export function wallState(events: readonly WallEvent[], receipt?: Receipt) {
  const tiles: Tile[] = [];
  const versions = new Map<string, Tile>();
  const helpers = new Map<string, Map<string, Verdict>>();
  const none = new Set<string>();
  const stopped = new Map<string, string>();
  const made = new Set<string>();
  let committed = false, finished = false, last = 0;
  for (const { seq, name, data } of [...events].sort((a, b) => a.seq - b.seq)) {
    if (!Number.isSafeInteger(seq) || seq <= last) continue;
    last = seq;
    const helper = data.helper;
    const hasHelper = typeof helper === "string" && helper;
    const helperStep = hasHelper && (name === "policy.loaded" || name === "card.none_unsent" || facts.has(name));
    if (finished && (name === "takeback.committed" || name === "receipt.ready" || helperStep)) {
      helpers.clear();
      none.clear();
      finished = false;
    }
    if (name === "takeback.committed") committed = true;
    if (name === "receipt.ready") finished = true;
    if (committed && hasHelper) {
      // A second policy makes the helper's earlier facts old.
      if (name === "policy.loaded") helpers.delete(helper);
      if (name === "card.none_unsent") none.add(helper);
      const fact = facts.get(name);
      if (fact) {
        const row = helpers.get(helper) ?? new Map<string, Verdict>();
        const check = name.split(".")[0]!;
        // Keep checks in event order even when the same check runs again.
        row.delete(check);
        row.set(check, fact);
        helpers.set(helper, row);
      }
    }
    const id = data.card ?? data.card_id;
    if (!validID(id)) continue;
    if (name === "card.queued" && !versions.has(id)) {
      if (typeof helper !== "string" || !helper || typeof data.picture !== "boolean") continue;
      const tile: Tile = { id, current: id, helper, template: typeof data.template === "string" ? data.template : "",
        picture: data.picture, state: "queued", photo: false, stamps: [] };
      versions.set(id, tile);
      tiles.push(tile);
      continue;
    }
    // Both rebuild outcomes name the original card in replaces; an older payload without it names the card itself.
    const rebuild = name === "card.rebuilt" || name === "card.not_rebuilt";
    const target = rebuild && typeof data.replaces === "string" ? data.replaces : name === "card.rebuilt" ? undefined : id;
    const tile = typeof target === "string" ? versions.get(target) : undefined;
    // A helper works on one card at a time. If its last card failed, the download belongs to that card.
    if (tile?.picture && name === "card.failed") stopped.set(tile.helper, tile.id);
    if (tile?.picture && name === "card.made") stopped.delete(tile.helper);
    if (!tile || tile.state === "sent" || (rebuild && !tile.picture)) continue;
    if (name === "card.released") {
      tile.state = "sent";
      tile.current = id;
      delete tile.reason;
    } else if (target === tile.id) {
      if (name === "card.rebuilt" && !versions.has(id)) {
        tile.state = "rebuilt";
        tile.current = id;
        versions.set(id, tile);
        delete tile.failedVersion;
        delete tile.reason;
      } else if (name === "card.not_rebuilt") {
        tile.state = "not_rebuilt";
        tile.current = tile.id;
        tile.failedVersion = versions.has(id) ? undefined : id;
        tile.reason = typeof data.reason === "string" ? data.reason.replaceAll("_", " ") : undefined;
      } else if (tile.state === "queued" || tile.state === "fetching") {
        if (name === "card.fetching") tile.state = "fetching";
        if (name === "card.made") {
          made.add(id);
          tile.state = "made";
          tile.photo = tile.picture && !committed;
        }
      }
    }
  }
  if (receipt) reconcile(tiles, receipt, versions);
  for (const tile of tiles) {
    const { state } = tile;
    const open = stopped.get(tile.helper);
    const final = state === "sent" || state === "rebuilt" || state === "not_rebuilt";
    if (tile.picture && state !== "sent") {
      tile.stamps = wallChecks(helpers.get(tile.helper), final).filter(s => {
        if (open) return open === tile.id || (s !== "cut" && s !== "not_cut");
        return s !== "cut" || !made.has(tile.id);
      });
    }
    if (final) tile.stamps.push(state);
  }
  return { tiles, noneUnsent: [...none], helpers };
}

type Options = {
  onRetry(): void;
  art?(template: string, item?: PlainItem): Element;
  helperArt?(helper: string): Element;
  /** Download a released card. The server refuses every other one. */
  load?(card: string): Promise<Blob>;
  receipt?(): Promise<Receipt>;
};
export type WallTile = Omit<Tile, "stamps" | "state"> & {
  state: Tile["state"] | "not_made";
  stamps: (Verdict | "photo")[];
  sticker?: Parameters<ReturnType<typeof createStickerLayer>["apply"]>[0];
};

/** Keep the picture of one released card. A download that fails is tried again twice. */
function createReleasedCard(load: Options["load"], label: string, onReady: () => void) {
  let wanted = "";
  let download: Promise<Blob> | undefined;
  let ready: HTMLElement | undefined;
  let url = "";
  let timer: number | undefined;
  function clear() {
    clearTimeout(timer);
    if (url) URL.revokeObjectURL(url);
    url = "";
    ready = undefined;
    download = undefined;
  }
  function attempt(card: string, left: number) {
    download = load!(card);
    void download.then(blob => {
      if (wanted !== card) return;
      url = URL.createObjectURL(blob);
      const image = new Image();
      image.alt = "";
      image.onload = () => {
        if (wanted !== card) return;
        if (label) {
          const link = document.createElement("a");
          link.href = url;
          link.target = "_blank";
          link.rel = "noopener";
          link.setAttribute("aria-label", label);
          link.append(image);
          ready = link;
        } else ready = image;
        onReady();
      };
      image.src = url;
    }).catch(() => {
      // The drawing stays. It never claims to be the card.
      if (wanted === card && left) timer = window.setTimeout(attempt, 2000, card, left - 1);
    });
  }
  return {
    want(card: string) {
      if (!load || wanted === card) return;
      clear();
      wanted = card;
      attempt(card, 2);
    },
    get: (card: string) => wanted === card ? ready : undefined,
    bytes: (card: string) => wanted === card ? download : undefined,
    destroy() {
      wanted = "";
      clear();
    },
  };
}

function makeTile(model: WallTile, { onRetry, art, helperArt, load, receipt }: Options, index: number) {
  const item = document.createElement("li");
  const face = document.createElement("div");
  face.className = "card-face";
  const version = document.createElement("strong");
  const stage = document.createElement("div");
  face.append(version, stage);
  if (helperArt && model.helper) face.append(helperArt(model.helper));
  const sticker = createStickerLayer(face);
  const row = document.createElement("div");
  row.className = "card-stamps";
  const stamps = new Map<Verdict | "photo", ReturnType<typeof createStamp>>();
  const reason = document.createElement("div");
  const retry = document.createElement("button");
  retry.type = "button";
  retry.textContent = words.common.retry;
  const owner = document.createElement("small");
  const plainName = plainItem(model.template);
  owner.textContent = !model.sticker ? model.helper : plainName ? words.wall[plainName] : words.wall.card + " " + (index + 1);
  item.append(face, owner, row);
  let currentVersion = model.id;
  const released = createReleasedCard(load, plainName ? "" : words.receipt.card + " " + (index + 1), () => place());
  let control: HTMLElement | undefined;
  function offerCheck(card: string) {
    if (!receipt || !load || plainName || item.dataset.state !== "rebuilt" || card !== currentVersion) {
      control?.remove();
      control = undefined;
      return;
    }
    if (control?.dataset.version === card) return;
    control?.remove();
    control = checkControl(card, receipt, released.bytes);
    item.append(control);
  }
  /** Show the real card, but only on the tile of the same version. */
  function place() {
    const picture = released.get(item.dataset.card!);
    offerCheck(item.dataset.card!);
    if (picture && !version.contains(picture)) {
      version.replaceChildren(picture);
      face.classList.add("has-card");
    }
  }
  function swap(card: string) {
    if (card !== currentVersion) return;
    item.dataset.card = card;
    if (art) version.replaceChildren(art(model.template, plainName));
    else version.textContent = card;
    face.classList.remove("has-card");
    place();
  }
  swap(model.id);
  return {
    item, tile: face, swap, hasStamp: true,
    show({ state, current, photo, id, stamps: next, reason: why, sticker: plan }: WallTile, restore: boolean, done: boolean) {
      currentVersion = current;
      item.dataset.state = state;
      if (state === "not_rebuilt" && item.dataset.card !== current) swap(current);
      // No helper makes an item without the picture, and a verdict ends the wait for a card.
      const waiting = (state === "queued" || state === "fetching") && !(plan && (plainName || next.length));
      const word = waiting || state === "not_made" || (state === "made" && !(plan && plainName)) ? words.wall[state] : "";
      // Write only a new word, so a screen reader and the page do not see it again on each event.
      if (stage.textContent !== word) {
        stage.textContent = word;
        if (state === "not_made") {
          const label = document.createElement("span");
          label.className = "verdict-stamp";
          label.dataset.stamp = label.textContent = word;
          stage.replaceChildren(label);
        }
      }
      if (plan) {
        if ((state === "sent" && item.dataset.card !== current) || (restore && state === "rebuilt")) swap(current);
        sticker.apply(plan);
        if (restore) face.querySelector(".placing")?.classList.remove("placing");
      } else if (state === "sent") {
        swap(current);
        sticker.apply(photo && id === current ? "kept" : "none");
      } else if (state === "rebuilt") {
        sticker.apply(reducedMotion()?.matches ? "none" : "peeled");
      } else if (photo) sticker.apply("placed");
      // Get a rebuilt card now, so that it is ready when the sweep swaps the tile.
      if (plainName || state === "sent" || state === "rebuilt") released.want(current);
      place();
      for (const [kind, stamp] of stamps) {
        if (next.includes(kind)) continue;
        stamp.destroy();
        stamps.delete(kind);
      }
      for (const kind of next) {
        if (stamps.has(kind)) continue;
        const stamp = createStamp(kind, !!plan);
        if (restore) stamp.el.classList.remove("landing");
        stamps.set(kind, stamp);
        row.append(stamp.el);
      }
      if (state === "not_rebuilt") {
        reason.textContent = plan ? "" : why ?? "";
        if (!reason.parentNode) item.append(reason);
      } else reason.remove();
      if (state === "not_rebuilt" && !done) {
        retry.onclick = onRetry;
        if (!retry.parentNode) item.append(retry);
      } else {
        retry.onclick = null;
        retry.remove();
      }
    },
    destroy() {
      retry.onclick = null;
      sticker.destroy();
      released.destroy();
      for (const stamp of stamps.values()) stamp.destroy();
      item.remove();
    },
  };
}

export function createCardWall(root: HTMLElement, options: Options) {
  const list = document.createElement("ul");
  list.className = "card-wall";
  list.setAttribute("aria-label", words.wall.cards);
  const live = document.createElement("div");
  live.className = "card-announcements";
  live.setAttribute("aria-live", "polite");
  root.append(list, live);
  const views = new Map<string, ReturnType<typeof makeTile>>();
  const sweeper = createSweeper(id => views.get(id));
  const history: WallEvent[] = [];
  const seen = new Set<number>();
  const announced = new Map<string, HTMLElement>();
  const empty = new Map<string, HTMLElement>();
  let destroyed = false;
  let receipt: Receipt | undefined;

  function apply(event: WallEvent) {
    // Keep every new sequence number, even a late one: wallState replays the history in order.
    if (destroyed || !Number.isSafeInteger(event.seq) || event.seq < 1 || seen.has(event.seq)) return;
    seen.add(event.seq);
    history.push(event);
    render(event);
  }

  function render(event?: WallEvent, model: { tiles: WallTile[]; noneUnsent: string[] } = wallState(history, receipt),
    status?: string) {
    const { tiles, noneUnsent } = model;
    const complete = (value: unknown) => value === "complete" || value === "already_taken_back";
    const done = complete(status) || receipt?.state === "done" ||
      history.some(e => e.name === "receipt.ready" && complete(e.data.status));
    const current = new Set<string>();
    for (const tile of tiles) {
      let view = views.get(tile.id);
      const lateQueue = !view && event?.name === "card.queued";
      if (!view) {
        view = makeTile(tile, options, views.size);
        views.set(tile.id, view);
        list.append(view.item);
      }
      view.show(tile, !event, done);
      if ((receipt || lateQueue) && tile.state === "rebuilt") view.swap(tile.current);
      for (const kind of tile.stamps) {
        const key = JSON.stringify([kind, kind === tile.state ? tile.id : tile.helper || tile.id]);
        current.add(key);
        if (announced.has(key)) continue;
        const message = document.createElement("div");
        announced.set(key, message);
        message.textContent = kind === "photo" ? words.wall.photo : words.stamp[kind];
        live.append(message);
      }
    }
    for (const [key, message] of announced) {
      if (current.has(key)) continue;
      message.remove();
      announced.delete(key);
    }
    for (const [helper, note] of empty) {
      if (noneUnsent.includes(helper)) continue;
      note.remove();
      empty.delete(helper);
    }
    for (const helper of noneUnsent) {
      if (empty.has(helper)) continue;
      const note = document.createElement("li");
      empty.set(helper, note);
      note.textContent = helper + " " + words.wall.none_unsent;
      list.append(note);
    }
    if (!event) return;
    const { name, data } = event;
    const id = data.card ?? data.card_id;
    if (name === "card.released" && tiles.some(t => t.current === id && t.state === "sent") ||
        name === "card.rebuilt" && tiles.some(t => t.id === data.replaces && t.current === id && t.state === "rebuilt")) {
      sweeper.onEvent({ ...event, name });
    }
  }
  return {
    apply,
    // A restored snapshot has no new event to animate.
    show(tiles: WallTile[], event?: WorkshopEvent, status?: string) {
      if (!destroyed) render(event, { tiles, noneUnsent: [] }, status);
    },
    reconcile(latest: Receipt) {
      if (destroyed) return;
      receipt = latest;
      const model = wallState(history, receipt);
      render(undefined, model);
      return model.helpers;
    },
    destroy() {
      destroyed = true;
      sweeper.destroy();
      for (const view of views.values()) view.destroy();
      views.clear();
      history.length = 0;
      seen.clear();
      list.remove();
      live.remove();
    },
  };
}
