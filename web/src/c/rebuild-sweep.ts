import { words } from "./words";
import type { WorkshopEvent } from "../api/events";
import { type colors, durations as d } from "../base/tokens.gen";
import { reducedMotion, watchMotion } from "./motion";
import "./rebuild-sweep.css";

type Tile = {
  tile: HTMLElement; color?: keyof typeof colors; hasStamp?: boolean; swap(card: string): void;
};
type Sweep = Tile & { replaces: string; card: string; cover: HTMLElement; timer?: number; swapped: boolean };

export function createSweeper(getTile: (id: string) => Tile | undefined) {
  const seen = new Set<string>(), sent = new Set<string>();
  const queue: { replaces: string; card: string }[] = [];
  const active = new Set<Sweep>();
  const labels = new Set<HTMLElement>();
  let next = 0, timer: number, destroyed = false;

  function remove(s: Sweep) {
    window.clearTimeout(s.timer);
    s.cover.remove();
    s.tile.classList.remove("sweeping");
    active.delete(s);
  }

  function swap(s: Sweep) {
    if (s.swapped) return;
    s.swapped = true;
    s.swap(s.card);
  }

  function instant(s: Sweep) {
    remove(s);
    swap(s);
    if (destroyed || s.hasStamp) return;
    const label = document.createElement("span");
    label.className = "rebuilt-label";
    label.textContent = words.stamp.rebuilt;
    s.tile.append(label);
    labels.add(label);
  }

  function rise(s: Sweep) {
    const { tile, cover } = s;
    active.add(s);
    tile.classList.add("sweeping");
    cover.className = "rebuild-cover";
    cover.setAttribute("aria-hidden", "true");
    cover.innerHTML = `<svg viewBox="0 0 120 120" preserveAspectRatio="none">
      <path d="M0 8 Q16 -3 31 6 T64 6 T95 6 Q108 0 120 5 V120 H0Z"/>
      <path d="M0 8 Q16 -3 31 6 T64 6 T95 6 Q108 0 120 5 V9 Q108 4 95 10
        T64 10 T31 10 Q16 1 0 12Z"/></svg>`;
    if (s.color) {
      const name = s.color.replace(/[A-Z]/g, letter => "-" + letter.toLowerCase());
      cover.querySelector("svg")!.style.fill = "var(--c-" + name + ")";
    }
    tile.append(cover);
    s.timer = window.setTimeout(() => {
      cover.classList.add("covered");
      swap(s);
      if (!active.has(s)) return;
      if (!tile.contains(cover)) tile.append(cover);
      s.timer = window.setTimeout(() => {
        cover.classList.add("revealing");
        s.timer = window.setTimeout(() => remove(s), d.rebuildReveal);
      }, d.rebuildHold);
    }, d.rebuildWave);
  }

  function drain() {
    window.clearTimeout(timer);
    while (queue.length && !destroyed) {
      const still = reducedMotion()?.matches;
      const delay = next - performance.now();
      if (!still && delay > 0) {
        timer = window.setTimeout(drain, Math.ceil(delay));
        return;
      }
      const { replaces, card } = queue.shift()!;
      if (sent.has(replaces) || sent.has(card)) continue;
      const entry = getTile(replaces);
      if (!entry) continue;
      const sweep = { ...entry, replaces, card, cover: document.createElement("div"), swapped: false };
      if (still) instant(sweep);
      else {
        rise(sweep);
        next = performance.now() + d.rebuildStagger;
      }
    }
  }
  const unwatch = watchMotion(still => {
    if (!still) return;
    for (const s of active) instant(s);
    drain();
  });

  return {
    onEvent({ name, data }: WorkshopEvent) {
      const { replaces } = data;
      const card = data.card ?? data.card_id;
      if (!destroyed && name === "card.released" && typeof card === "string" && card) {
        sent.add(card);
        for (const s of active) if (s.replaces === card || s.card === card) remove(s);
        return;
      }
      if (destroyed || name !== "card.rebuilt" || typeof replaces !== "string" ||
          typeof card !== "string" || !card || !replaces || seen.has(replaces)) return;
      seen.add(replaces);
      queue.push({ replaces, card });
      drain();
    },
    destroy() {
      destroyed = true;
      unwatch();
      window.clearTimeout(timer);
      queue.length = 0;
      for (const s of active) remove(s);
      for (const label of labels) label.remove();
      labels.clear();
    },
  };
}
