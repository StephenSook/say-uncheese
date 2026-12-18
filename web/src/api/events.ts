import { ApiError, type Api } from "./client";
import type { components } from "./schema";

type WireEvent = components["schemas"]["Event"];
export type WorkshopEvent = Omit<WireEvent, "data"> & { data: Record<string, unknown> };

const names = {
  "workshop.ready": true, "grant.loaded": true, "card.queued": true,
  "card.fetching": true, "card.made": true, "card.released": true,
  "takeback.committed": true, "policy.loaded": true, "download.cut": true,
  "fetch.denied": true, "regrant.refused": true, "card.rebuilt": true,
  "card.not_rebuilt": true, "receipt.ready": true, "download.none_open": true,
  "card.none_unsent": true, "access.requested": true, "download.not_cut": true,
  "fetch.not_denied": true, "fetch.could_not_check": true,
  "regrant.allowed": true, "regrant.could_not_check": true,
} satisfies Record<WireEvent["name"], true>;

const timestamp = /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)$/i;

export function parseEvent(line: string): WorkshopEvent | undefined {
  let row;
  try { row = JSON.parse(line); } catch { return; }
  if (row && Object.keys(row).length === 4 && Number.isSafeInteger(row.seq) && row.seq > 0 &&
      typeof row.name === "string" && Object.hasOwn(names, row.name) &&
      typeof row.time === "string" && timestamp.test(row.time) && Number.isFinite(Date.parse(row.time)) &&
      row.data && typeof row.data === "object" && !Array.isArray(row.data)) return row;
}

async function* lines(body: ReadableStream<Uint8Array>, signal: AbortSignal) {
  const reader = body.getReader();
  const cancel = () => { void reader.cancel().catch(() => {}); };
  signal.addEventListener("abort", cancel);
  const decoder = new TextDecoder("utf-8", { fatal: true });
  let pending = "";
  try {
    while (!signal.aborted) {
      const { done, value } = await reader.read();
      pending += decoder.decode(value, { stream: !done });
      const parts = pending.split("\n");
      pending = parts.pop()!;
      yield* parts;
      if (done) {
        if (pending) yield pending;
        return;
      }
    }
  } catch {
    // Discard a torn line. The next request replays it from the event log.
  } finally {
    signal.removeEventListener("abort", cancel);
    cancel();
    reader.releaseLock();
  }
}

function pause(ms: number, signal: AbortSignal) {
  return new Promise<void>(resolve => {
    const timer = setTimeout(finish, ms);
    function finish() {
      clearTimeout(timer);
      signal.removeEventListener("abort", finish);
      resolve();
    }
    signal.addEventListener("abort", finish);
  });
}

type Options = {
  after: number;
  signal: AbortSignal;
  onEvent: (event: WorkshopEvent) => void;
};

export async function follow(api: Api, { after, signal, onEvent }: Options) {
  let delay = 500;
  while (!signal.aborted) {
    const body = await api.events(after, signal).catch(error => {
      if (error instanceof ApiError && [401, 403].includes(error.status)) throw error;
    });
    if (body) {
      for await (const line of lines(body, signal)) {
        if (signal.aborted) return;
        const event = parseEvent(line);
        if (!event || event.seq > after + 1) break;
        if (event.seq <= after) continue;
        onEvent(event);
        after = event.seq;
        delay = 500;
      }
    }
    if (signal.aborted) return;
    await pause(delay, signal);
    delay = Math.min(5000, delay * 2);
  }
}
