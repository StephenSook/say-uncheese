import { words } from "./words";
import type { WorkshopEvent } from "../api/events";
import { durations, reduced } from "../base/tokens.gen";
import { reducedMotion, watchMotion } from "./motion";
import "./sticker.css";

type State = "none" | "placed" | "peeled" | "kept";

export function stickerPlan(events: readonly WorkshopEvent[]) {
  const plan = new Map<string, State>();
  const photos = new Set<string>(), sent = new Set<string>();
  let takenBack = false;
  for (const { name, data } of [...events].sort((a, b) => a.seq - b.seq)) {
    if (name === "takeback.committed") {
      takenBack = true;
      for (const [id, state] of plan) if (state === "placed") plan.set(id, "peeled");
      continue;
    }
    const id = data.card ?? data.card_id;
    if (typeof id !== "string" || !id) continue;
    if (name === "card.queued" && !plan.has(id)) {
      plan.set(id, "none");
      if (data.picture === true) photos.add(id);
    }
    if (!photos.has(id)) continue;
    if (name === "card.released") {
      sent.add(id);
      if (plan.get(id) !== "none") plan.set(id, "kept");
    }
    // After the take-back no card can carry the photo, so a late "made" places nothing.
    if (name === "card.made" && plan.get(id) === "none" && !takenBack) {
      plan.set(id, sent.has(id) ? "kept" : "placed");
    }
  }
  return plan;
}

export function staggered<T>(list: readonly T[], gap: number, fn: (value: T) => void) {
  const motion = reducedMotion();
  let timer: number, index = 0;
  let cancelled = false;
  function cancel() {
    cancelled = true;
    window.clearTimeout(timer);
    motion?.removeEventListener("change", change);
  }
  function change() {
    if (motion?.matches) {
      window.clearTimeout(timer);
      run();
    }
  }
  function run() {
    while (!cancelled && index < list.length) {
      fn(list[index++]!);
      if (!cancelled && index < list.length && gap > 0 && !motion?.matches) {
        timer = window.setTimeout(run, gap);
        return;
      }
    }
    cancel();
  }
  motion?.addEventListener("change", change);
  run();
  return cancel;
}

export function createStickerLayer(tile: HTMLElement) {
  const sticker = document.createElement("span");
  sticker.className = "sticker";
  sticker.setAttribute("aria-hidden", "true");
  sticker.innerHTML = '<span class="sticker-front"></span><span class="sticker-fold"></span>';
  const label = document.createElement("span");
  label.className = "sticker-label";
  label.textContent = words.common.takenBack;
  let timer: number;
  let fade: Animation | undefined;
  let destroyed = false, kept = false;
  tile.classList.add("sticker-tile");

  function finish(still: boolean) {
    fade?.cancel();
    delete sticker.dataset.lifting;
    sticker.remove();
    if (still) tile.append(label);
  }
  function lift(still: boolean) {
    window.clearTimeout(timer);
    sticker.classList.remove("placing");
    sticker.classList.toggle("peeling", !still);
    if (still) {
      // A short opacity fade is the one sticker effect allowed in reduced motion.
      fade = sticker.animate?.([{ opacity: 1 }, { opacity: 0 }], { duration: reduced.peelOff, fill: "both" });
    }
    timer = window.setTimeout(() => finish(still), (still ? reduced : durations).peelOff);
  }
  const unwatch = watchMotion(still => {
    if (!still || !sticker.parentNode) return;
    sticker.classList.remove("placing");
    if (sticker.classList.contains("peeling")) lift(true);
  });

  const layer = {
    apply(state: State) {
      if (destroyed || kept) return;
      if (state === "placed") return layer.place();
      if (state === "peeled") return layer.peel();
      window.clearTimeout(timer);
      finish(false);
      label.remove();
      if (state === "kept") {
        kept = true;
        sticker.className = "sticker";
        tile.append(sticker);
      }
    },
    place() {
      if (destroyed || sticker.parentNode) return;
      label.remove();
      sticker.className = reducedMotion()?.matches ? "sticker" : "sticker placing";
      tile.append(sticker);
    },
    peel() {
      if (destroyed || kept || !sticker.parentNode || sticker.dataset.lifting) return;
      sticker.dataset.lifting = "true";
      lift(!!reducedMotion()?.matches);
    },
    destroy() {
      destroyed = true;
      unwatch();
      window.clearTimeout(timer);
      finish(false);
      label.remove();
      tile.classList.remove("sticker-tile");
    },
  };
  return layer;
}
