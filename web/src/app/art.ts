import { cardArt, helpers, sceneArt } from "../c/cards.gen";

// Vite lists the files at build time. Public assets are served from /art/.
const paths = new Set(Object.keys(import.meta.glob("/public/art/*.{webp,png,svg}")));
type Slot = keyof typeof sceneArt;

function file(slot: Slot) {
  return ["webp", "png", "svg"].map(ext => "/art/" + slot + "." + ext)
    .find(url => paths.has("/public" + url));
}

export function art(slot: Slot) {
  const frame = document.createElement("span");
  frame.dataset.art = slot;
  frame.setAttribute("aria-hidden", "true");
  const fit = slot === "table" ? "none" : "xMidYMid meet";
  frame.innerHTML = `<svg viewBox="0 0 100 100" preserveAspectRatio="${fit}">${sceneArt[slot]}</svg>`;
  const url = file(slot);
  if (url) {
    const image = new Image();
    image.alt = "";
    image.onload = () => frame.replaceChildren(image);
    image.src = url;
  }
  return frame;
}

export function helperArt(id: string) {
  const frame = art(helpers.get(id) ?? "helper");
  frame.className = "helper-art";
  return frame;
}

/** The small drawing of a picture card, with an empty window for the photo. */
export function cardDrawing(template: string) {
  const name = template.replace(/-v1$/, "");
  const key = Object.hasOwn(cardArt, name) ? name as keyof typeof cardArt : "globe";
  const frame = document.createElement("span");
  frame.className = "card-art";
  frame.dataset.art = key;
  frame.setAttribute("aria-hidden", "true");
  frame.innerHTML = '<svg viewBox="0 0 100 140">' + cardArt[key] + "</svg>";
  return frame;
}

export function drawingAssets() {
  const items = [];
  for (const slot of ["wordmark", "helper", "table"] as const) {
    const url = file(slot);
    if (!url) continue;
    items.push({ url, async decode() {
      const image = new Image();
      image.src = url;
      await image.decode();
    } });
  }
  return items;
}
