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
  for (const [i, tile] of tiles.entries()) {
    if (!tile.released || signal.aborted) continue;
    const blob = await api.card(tile.id);
    if (signal.aborted) break;
    const link = document.createElement("a");
    const url = URL.createObjectURL(blob);
    signal.addEventListener("abort", () => URL.revokeObjectURL(url), { once: true });
    link.href = url;
    link.textContent = "Open card " + (i + 1);
    link.target = "_blank";
    link.rel = "noopener";
    section.append(link);
  }
  return section;
}
