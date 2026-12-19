import { durations as d } from "../base/tokens.gen";
import { reducedMotion } from "./motion";
import "./window-dive.css";

const seen = "su.intro.seen";
export function shouldPlayIntro(location: Pick<Location, "search" | "pathname">,
    storage: Pick<Storage, "getItem">, reducedMotion: boolean) {
  const query = new URLSearchParams(location.search);
  if (reducedMotion || query.getAll("intro").includes("0") ||
      location.pathname.startsWith("/r/") || query.has("receipt")) return false;
  try { return storage.getItem(seen) === null; }
  catch { return false; }
}

type Dive = { intro: HTMLElement; main: HTMLElement; target: Element; heading: HTMLElement; onDone(): void };

export function playWindowDive({ intro, main, target, heading, onDone }: Dive) {
  const motion = reducedMotion();
  const previous = history.scrollRestoration;
  let entrance: number, safety: number;
  let finished = false;
  function escape(e: KeyboardEvent) { if (e.key === "Escape") finish(); }
  function changed() { if (motion?.matches) finish(); }
  function end(e: Event) { if (e.target === intro) finish(); }
  function finish() {
    if (finished) return;
    finished = true;
    window.clearTimeout(entrance);
    window.clearTimeout(safety);
    motion?.removeEventListener("change", changed);
    window.removeEventListener("keydown", escape);
    window.removeEventListener("pagehide", finish);
    intro.removeEventListener("click", finish);
    intro.removeEventListener("animationend", end);
    intro.remove();
    main.classList.remove("dive-wait", "dive-enter");
    main.removeAttribute("inert");
    main.inert = false;
    history.scrollRestoration = previous;
    if (!heading.hasAttribute("tabindex")) heading.tabIndex = -1;
    heading.focus({ preventScroll: true });
    onDone();
  }

  const handle = { skip: finish, destroy: finish };
  const box = target.getBoundingClientRect();
  if (motion?.matches || !box.width || !box.height) {
    finish();
    return handle;
  }
  try { sessionStorage.setItem(seen, "1"); } catch { /* Storage is optional. */ }
  history.scrollRestoration = "manual";
  main.inert = true;
  main.setAttribute("inert", "");
  main.classList.add("dive-wait");
  const frame = intro.getBoundingClientRect();
  const x = box.left + box.width / 2, y = box.top + box.height / 2;
  const scale = 1.06 * Math.max(innerWidth / box.width, innerHeight / box.height);
  intro.style.transformOrigin = (x - frame.left) + "px " + (y - frame.top) + "px";
  intro.style.setProperty("--zoom", String(scale));
  intro.style.setProperty("--dx", innerWidth / 2 - x + "px");
  intro.style.setProperty("--dy", innerHeight / 2 - y + "px");
  intro.addEventListener("click", finish);
  intro.addEventListener("animationend", end);
  window.addEventListener("keydown", escape);
  window.addEventListener("pagehide", finish);
  motion?.addEventListener("change", changed);
  intro.classList.add("window-dive");
  entrance = window.setTimeout(() => main.classList.replace("dive-wait", "dive-enter"), d.introPageEntrance);
  safety = window.setTimeout(finish, d.introDive + d.introSafety);
  return handle;
}
