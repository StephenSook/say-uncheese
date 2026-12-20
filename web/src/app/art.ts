import { cardArt } from "../c/cards.gen";

// Vite lists the files at build time. Public assets are served from /art/.
const paths = new Set(Object.keys(import.meta.glob("/public/art/*.{webp,png,svg}")));
const drawings = {
  wordmark: `
    <rect x="10" y="19" width="80" height="61" rx="7" class="holly"/>
    <path d="M12 23L50 56L88 23M12 77L38 46M88 77L62 46"/>
    <path class="gold" d="M50 30L56 43L71 45L60 55L63 70L50 63L37 70L40 55L29 45L44 43Z"/>`,
  helper: `
    <path class="snow" d="M20 96Q16 62 48 59Q82 60 81 96Z"/>
    <path class="holly" d="M56 67L57 94L70 92L66 63Z"/>
    <path class="holly" d="M23 58Q43 66 74 56L73 69Q46 77 23 69Z"/>
    <path class="snow" d="M22 31Q9 69 49 65Q85 64 76 29Z"/>
    <path class="holly" d="M21 34Q25 -7 71 9L88 20L75 22L74 35Z"/>
    <circle class="snow" cx="87" cy="20" r="8"/>
    <rect class="snow" x="16" y="24" width="63" height="12" rx="6" transform="rotate(-6 48 30)"/>
    <path d="M36 46V49M60 43V46M39 56Q48 63 57 55"/>
    <path class="gold" d="M47 46L57 49L47 53Z"/>
    <path class="pink" d="M26 53L31 52M65 49L70 48"/>
    <g transform="rotate(17 87 66)">
      <path class="gold" d="M81 53L87 38L93 53V90H81Z"/>
      <path class="pink" d="M81 81H93V90H81Z"/>
      <path d="M81 53H93M85 44H89"/>
    </g>
    <path class="pine" d="M71 83Q66 75 74 75Q74 64 85 66Q98 69 87 84Z"/>`,
  table: `<path class="gold" d="M2 15Q46 8 98 15V78H2Z"/>
    <path fill="none" d="M3 42L97 39M14 58L36 57M80 26L91 26"/>`,
  envelope: `<rect x="12" y="24" width="76" height="54" rx="5" class="snow"/>
    <path fill="none" d="M14 27L50 56L86 27M14 75L39 48M86 75L61 48"/>
    <circle class="holly" cx="50" cy="55" r="9"/>`,
  tag: `<path class="snow" d="M34 12L66 12L80 31V88H20V31Z"/>
    <circle class="gold" cx="50" cy="29" r="6"/>
    <path fill="none" d="M50 29Q58 12 74 6M34 54H66M34 68H58"/>`,
};
type Slot = keyof typeof drawings;

function file(slot: Slot) {
  return ["webp", "png", "svg"].map(ext => "/art/" + slot + "." + ext)
    .find(url => paths.has("/public" + url));
}

export function art(slot: Slot) {
  const frame = document.createElement("span");
  frame.dataset.art = slot;
  frame.setAttribute("aria-hidden", "true");
  const fit = slot === "table" ? "none" : "xMidYMid meet";
  frame.innerHTML = `<svg viewBox="0 0 100 100" preserveAspectRatio="${fit}">${drawings[slot]}</svg>`;
  const url = file(slot);
  if (url) {
    const image = new Image();
    image.alt = "";
    image.onload = () => frame.replaceChildren(image);
    image.src = url;
  }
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
