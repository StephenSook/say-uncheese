// A poll can be empty or carry several newline-delimited workshop events.
export function helperRequests(events: string): string[] {
  for (const line of events.split("\n")) {
    if (!line.trim()) continue;
    let event;
    try { event = JSON.parse(line); } catch { continue; }
    if (event?.name !== "workshop.ready") continue;
    const helpers = event.data?.helpers;
    if (Array.isArray(helpers) && helpers.every(h => typeof h === "string" && h.trim()) &&
        new Set(helpers).size === helpers.length) {
      return helpers.map(h => h + " wants to fetch your picture");
    }
  }
  return [];
}

export function approvalStatus(requests: string[], visible: (string | null)[]) {
  if (!requests.length) return "Waiting for the helper list from workshop.ready";
  const missing = requests.filter(name => !visible.includes(name));
  if (missing.length) {
    return `${requests.length - missing.length} of ${requests.length} helpers asked. Missing: ${missing.join(", ")}`;
  }
  if (visible.length !== requests.length) return "Unexpected extra approval requests";
  return "ready";
}
