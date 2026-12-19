import type { Stamp, Tile } from "./flow";

const icons: Record<Stamp, string> = {
  "Has your photo": "▣", "Rebuilt": "✓", "Not rebuilt yet": "…", "Not made": "✕",
  "Stopped by OpenShell": "⊘", "Refused": "✕",
  "Not stopped": "▲", "Not refused": "◆", "Not blocked": "■", "Couldn't check": "?",
};

export function wall() {
  const list = document.createElement("ul");
  list.setAttribute("aria-live", "polite");
  list.setAttribute("aria-label", "Cards");
  function show(tiles: Tile[]) {
    for (const [index, tile] of tiles.entries()) {
      // Rebuilds change the version in a slot, never the order of the wall.
      let item = list.children.item(index);
      if (!item) {
        item = document.createElement("li");
        item.append(document.createTextNode(""));
        list.append(item);
      }
      item.setAttribute("data-card", tile.id);
      const title = "Card " + (index + 1) + " (" + tile.id + ")" + (tile.released ? " Sent (demo)" : "");
      if (item.firstChild!.textContent !== title) item.firstChild!.textContent = title;
      for (const child of Array.from(item.children)) {
        if (!tile.stamps.some(s => s === child.getAttribute("data-stamp"))) child.remove();
      }
      for (const stamp of tile.stamps) {
        if (item.querySelector('[data-stamp="' + stamp + '"]')) continue;
        const label = document.createElement("span");
        label.dataset.stamp = stamp;
        if (stamp.startsWith("Not ") || stamp === "Couldn't check") label.style.color = "#942b15";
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
