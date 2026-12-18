import type { Stamp, Tile } from "./flow";

const icons: Record<Stamp, string> = {
  "Has your photo": "▣", "Rebuilt": "✓", "Not rebuilt yet": "…",
  "Stopped by OpenShell": "⊘", "Refused": "✕",
};

export function wall() {
  const list = document.createElement("ul");
  list.setAttribute("aria-live", "polite");
  list.setAttribute("aria-label", "Cards");
  const entries = new Map<string, HTMLLIElement>();
  function show(tiles: Tile[]) {
    for (const [index, tile] of tiles.entries()) {
      let item = entries.get(tile.id);
      if (!item) {
        item = document.createElement("li");
        item.textContent = "Card " + (index + 1);
        list.append(item);
        entries.set(tile.id, item);
      }
      for (const child of Array.from(item.children)) {
        if (!tile.stamps.some(s => s === child.getAttribute("data-stamp"))) child.remove();
      }
      for (const stamp of tile.stamps) {
        if (item.querySelector('[data-stamp="' + stamp + '"]')) continue;
        const label = document.createElement("span");
        label.dataset.stamp = stamp;
        const icon = document.createElement("i");
        icon.setAttribute("aria-hidden", "true");
        icon.textContent = icons[stamp] + " ";
        label.append(icon, stamp);
        item.append(label);
      }
    }
  }
  return { list, show };
}
