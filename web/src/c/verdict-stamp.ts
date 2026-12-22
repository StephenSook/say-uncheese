import { reducedMotion } from "./motion";
import type { Result } from "../check/check";
import { words } from "./words";
import "./verdict-stamp.css";

export type Verdict = keyof typeof words.stamp;

const shapes = {
  circle: "M16 2a14 14 0 1 0 0 28a14 14 0 1 0 0-28Z",
  square: "M3 3L29 2L30 29L2 30Z",
  ticket: "M2 5H30V12Q23 16 30 20V27H2V20Q9 16 2 12Z",
  burst: "M16 1L20 6L27 5L26 12L31 16L26 20L27 27L20 26L16 31L12 26L5 27L6 20L1 16L6 12L5 5L12 6Z",
};

const marks: Record<Verdict | "photo" | Result, [keyof typeof shapes, string]> = {
  Pass: ["circle", "M9 16L14 21L23 11"],
  Differs: ["square", "M9 9L23 23M9 23L23 9"],
  "Could not check": ["ticket", "M12 12A4 4 0 1 1 18 15L16 17V18M16 23V22"],
  photo: ["square", "M7 8H25V24H7ZM8 21L14 15L18 19L21 16L25 20M20 12H21"],
  cut: ["square", "M9 9L23 23M9 23L23 9"],
  denied: ["circle", "M8 16H24"],
  refused: ["ticket", "M22 20V14H11M15 10L11 14L15 18"],
  not_cut: ["burst", "M16 10V17M16 22V21"],
  not_denied: ["square", "M8 16H24M18 10L24 16L18 22"],
  allowed: ["circle", "M10 15V24H22V15ZM13 15V11A4 4 0 0 1 21 11"],
  unchecked: ["circle", "M12 12A4 4 0 1 1 18 15L16 17V18M16 23V22"],
  none_open: ["square", "M8 16H13L15 19H18L20 16H24M8 16V23H24V16L21 9H11Z"],
  sent: ["ticket", "M9 11H23V21H9ZM9 11L16 17L23 11"],
  rebuilt: ["burst", "M9 16L14 21L23 11"],
  not_rebuilt: ["square", "M12 10V22M20 10V22"],
  unchanged: ["circle", "M9 13H23M9 19H23"],
  changed: ["burst", "M9 13H23M9 19H23M20 9L12 23"],
};

export function createStamp(kind: Verdict | "photo" | Result, workshop = false) {
  const el = document.createElement("span");
  const [shape, icon] = marks[kind];
  el.className = "verdict-stamp";
  const label = kind === "photo" ? words.wall.photo :
    workshop && kind === "sent" ? words.receipt.S :
    kind === "Pass" || kind === "Differs" || kind === "Could not check" ? kind : words.stamp[kind];
  el.dataset.verdict = kind;
  // The workshop tracks the flow's named stamps separately from helper details.
  if (!workshop) el.dataset.stamp = kind;
  else if (["photo", "cut", "refused", "rebuilt", "not_rebuilt"].includes(kind)) el.dataset.stamp = label;
  el.dataset.shape = shape;
  el.innerHTML = `<svg viewBox="0 0 32 32" aria-hidden="true">` +
    `<path d="${shapes[shape]}"/><path d="${icon}"/></svg>`;
  el.append(label);
  if (!reducedMotion()?.matches) el.classList.add("landing");
  return { el, destroy() { el.remove(); } };
}
