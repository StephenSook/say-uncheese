import type { Api } from "../api/client";
import type { Tile } from "./flow";

export async function receipt(api: Api, tiles: Tile[], signal: AbortSignal, status?: string) {
  const result = await api.receipt();
  const totals = result.totals && typeof result.totals === "object" ? result.totals : result;
  const section = document.createElement("section");
  const outcome = status ?? result.takeback;
  if (outcome !== "complete" && outcome !== "already_taken_back") {
    const notice = document.createElement("p");
    notice.textContent = outcome === "no_helpers" ? "No helper started" : "Take-back incomplete";
    section.append(notice);
  }
  for (const [name, count] of Object.entries(totals)) {
    if (typeof count !== "number") continue;
    const row = document.createElement("p");
    row.textContent = name.replaceAll("_", " ") + " " + count;
    section.append(row);
  }
  // Direct links cannot send a bearer header. Fetch first and keep each URL local.
  if (signal.aborted) return section;
  const released = [...tiles.entries()].filter(([, tile]) => tile.released);
  const cards = await Promise.allSettled(released.map(async ([, tile]) => api.card(tile.id)));
  for (const [index, card] of cards.entries()) {
    if (signal.aborted) break;
    const number = released[index]![0] + 1;
    if (card.status === "rejected") {
      const message = document.createElement("p");
      message.textContent = "Card " + number + " unavailable";
      section.append(message);
      continue;
    }
    const link = document.createElement("a");
    const url = URL.createObjectURL(new Blob([card.value], { type: "image/png" }));
    signal.addEventListener("abort", () => URL.revokeObjectURL(url), { once: true });
    link.href = url;
    link.textContent = "Open card " + number;
    link.target = "_blank";
    link.rel = "noopener";
    section.append(link);
  }
  return section;
}
