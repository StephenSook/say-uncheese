import { Api, ApiError, type Workshop } from "../api/client";
import type { State } from "./flow";

function waitForRetry(signal: AbortSignal) {
  return new Promise<void>(resolve => {
    const timer = setTimeout(finish, 10_000);
    function finish() {
      clearTimeout(timer);
      signal.removeEventListener("abort", finish);
      resolve();
    }
    signal.addEventListener("abort", finish, { once: true });
  });
}

// Only retry creation. The caller keeps the prepared drawing in memory.
export class WorkshopApi extends Api {
  constructor(workshop: Workshop | undefined, private readonly signal: AbortSignal,
    private readonly view: { busy(fix: string, first: boolean): void; available(): void }) {
    super(workshop);
  }

  startCheckIns(screen: () => State["screen"]) {
    const beat = setInterval(() => {
      if (document.visibilityState === "visible" && this.workshop && screen() !== "receipt") {
        void this.receipt().catch(() => {});
      }
    }, 45_000);
    this.signal.addEventListener("abort", () => clearInterval(beat), { once: true });
  }

  override async open(senderName?: string) {
    let waiting = false;
    // Let go of the old workshop or this tab waits for itself.
    this.workshop = undefined;
    while (!this.signal.aborted) {
      try {
        const workshop = await super.open(senderName);
        this.signal.throwIfAborted();
        if (waiting) this.view.available();
        return workshop;
      } catch (error) {
        if (this.signal.aborted || !(error instanceof ApiError) ||
            error.status !== 503 || error.error !== "busy") throw error;
        this.view.busy(error.fix, !waiting);
        waiting = true;
        await waitForRetry(this.signal);
      }
    }
    throw this.signal.reason;
  }
}
