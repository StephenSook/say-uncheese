import { ApiError, type Api } from "./client";
import type { components } from "./schema";

type WireEvent = components["schemas"]["Event"];
export type WorkshopEvent = Omit<WireEvent, "data"> & { data: Record<string, unknown> };

const names = {
  "workshop.ready": true, "grant.loaded": true, "card.queued": true,
  "card.fetching": true, "card.made": true, "card.failed": true, "card.released": true,
  "takeback.committed": true, "policy.loaded": true, "download.cut": true,
  "fetch.denied": true, "regrant.refused": true, "card.rebuilt": true,
  "card.not_rebuilt": true, "receipt.ready": true, "download.none_open": true,
  "card.none_unsent": true, "access.requested": true, "download.not_cut": true,
  "fetch.not_denied": true, "fetch.could_not_check": true,
  "regrant.allowed": true, "regrant.could_not_check": true,
} satisfies Record<WireEvent["name"], true>;

const timestamp = /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)$/i;

function parseLine(line: string): { seq: number; event?: WorkshopEvent } | undefined {
  let row;
  try { row = JSON.parse(line); } catch { return; }
  if (!row || !Number.isSafeInteger(row.seq) || row.seq <= 0 ||
      typeof row.name !== "string" || !row.name) return;
  if (Object.keys(row).length === 4 &&
      typeof row.time === "string" && timestamp.test(row.time) && Number.isFinite(Date.parse(row.time)) &&
      row.data && typeof row.data === "object" && !Array.isArray(row.data)) {
    if (!Object.hasOwn(names, row.name)) return { seq: row.seq };
    return { seq: row.seq, event: row };
  }
}

export function parseEvent(line: string): WorkshopEvent | undefined {
  return parseLine(line)?.event;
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
    // Report a torn stream so the caller can distinguish it from a quiet poll.
    yield undefined;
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
  onSkip?: (seq: number) => void;
  onStall?: (stalled: boolean) => void;
};

export async function follow(api: Api, { after, signal, onEvent, onSkip, onStall }: Options) {
  let delay = 500;
  let misses = 0;
  while (!signal.aborted) {
    let failed = false;
    const body = await api.events(after, signal).catch(error => {
      if (error instanceof ApiError && [401, 403, 404, 410].includes(error.status)) throw error;
      // The client reports a 200 with Content-Length: 0 as missing data.
      failed = !(error instanceof ApiError && error.status === 200);
    });
    if (body) {
      for await (const line of lines(body, signal)) {
        if (signal.aborted) return;
        const row = line === undefined ? undefined : parseLine(line);
        if (!row || row.seq > after + 1) {
          failed = true;
          break;
        }
        if (row.seq <= after) continue;
        if (misses >= 3) onStall?.(false);
        if (signal.aborted) return;
        misses = 0;
        after = row.seq;
        delay = 500;
        if (row.event) onEvent(row.event);
        else onSkip?.(after);
      }
    }
    if (signal.aborted) return;
    if (failed) {
      misses++;
      if (misses === 3) onStall?.(true);
      if (signal.aborted) return;
      await pause(delay, signal);
      delay = Math.min(5000, delay * 2);
      continue;
    }
    // A clean reply, quiet or not, proves the stream works again.
    if (misses >= 3) onStall?.(false);
    if (signal.aborted) return;
    misses = 0;
    // The server long-polls, so a clean reply never needs a growing wait.
    delay = 500;
    await pause(delay, signal);
  }
}
