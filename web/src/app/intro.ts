import display from "@fontsource/protest-riot/files/protest-riot-latin-400-normal.woff2";
import body from "@fontsource-variable/shantell-sans/files/shantell-sans-latin-full-normal.woff2";
import { reducedMotion } from "../c/motion";
import { createPostmarkLoader } from "../c/postmark-loader";
import { playWindowDive, shouldPlayIntro } from "../c/window-dive";
import { words } from "../c/words";
import { art, drawingAssets } from "./art";

export function welcome(main: HTMLElement, heading: HTMLElement) {
  const motion = reducedMotion();
  const storage = { getItem: (key: string) => sessionStorage.getItem(key) };
  if (!shouldPlayIntro(location, storage, !!motion?.matches)) return;

  const intro = document.createElement("div");
  intro.className = "workshop-intro";
  const target = document.createElement("div");
  target.className = "workshop-window";
  target.append(art("helper"), art("table"));
  const skip = document.createElement("button");
  skip.type = "button";
  skip.textContent = words.loader.skip;
  skip.className = "skip-dive";
  main.inert = true;
  main.setAttribute("inert", "");
  main.before(intro);
  intro.append(target);
  let dive: ReturnType<typeof playWindowDive> | undefined;
  function start() {
    if (dive) return dive;
    loader.destroy();
    window.removeEventListener("keydown", escape);
    motion?.removeEventListener("change", changed);
    intro.after(skip);
    dive = playWindowDive({ intro, main, target, heading, onDone: () => skip.remove() });
    skip.onclick = dive.skip;
    if (skip.isConnected) skip.focus({ preventScroll: true });
    return dive;
  }
  function escape(e: KeyboardEvent) { if (e.key === "Escape") start().skip(); }
  function changed() { if (motion?.matches) start().skip(); }
  const fonts = [display, body].map(url => ({
    url, decode: (bytes: Uint8Array) => new FontFace("Workshop", bytes.slice().buffer).load(),
  }));
  const loader = createPostmarkLoader(intro, {
    items: [...fonts, ...drawingAssets()], onReady: start, onSkip: () => start().skip(),
  });
  window.addEventListener("keydown", escape);
  motion?.addEventListener("change", changed);
  loader.start();
  return { destroy() { start().destroy(); } };
}
