import type { Api } from "../api/client";
import type { Tile } from "./flow";

const labels = {
  N: "cards to rebuild", K: "rebuilt", F: "failed", pending: "pending", unverified: "unverified",
  D: "sent after take-back (demo)", S: "already sent (demo)", U: "other items unchanged",
  U_changed: "other items changed", U_unknown: "other items unknown",
};

function count(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

function outcomeMessage(status: unknown) {
  switch (status) {
    case "complete": return "Take-back complete";
    case "no_helpers":
    case "already_taken_back": return "Already taken back";
    case "superseded": return "Replaced";
    default: return "Take-back incomplete";
  }
}

export async function receipt(api: Api, tiles: Tile[], signal: AbortSignal, status?: string, again?: Node) {
  const result = await api.receipt();
  const section = document.createElement("section");
  const notice = document.createElement("p");
  const outcome = result.takeback ?? status;
  notice.textContent = outcomeMessage(outcome);
  section.append(notice);
  // With no helpers the room stays failed, but the picture was withdrawn.
  if (again && outcome !== "no_helpers" && (result.state === "ready" || result.state === "failed")) {
    section.append(again);
  }
  const { N, K, F, pending, unverified, D } = result;
  if (!count(N) || !count(K) || !count(F) || !count(pending) || !count(unverified) ||
      K + F + pending + unverified !== N || D !== 0) {
    const warning = document.createElement("p");
    warning.role = "alert";
    warning.textContent = "Check this receipt. The counts do not match the take-back rules.";
    section.append(warning);
  }
  const rows: [string, unknown][] = Object.entries(labels).map(([name, label]) => [label, result[name]]);
  if (result.totals && typeof result.totals === "object" && !rows.some(([, value]) => count(value))) {
    for (const [name, value] of Object.entries(result.totals)) {
      rows.push([name === "already_sent" ? labels.S : name.replaceAll("_", " "), value]);
    }
  }
  for (const [label, value] of rows) {
    if (typeof value !== "number") continue;
    const row = document.createElement("p");
    row.textContent = label + " " + value;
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
