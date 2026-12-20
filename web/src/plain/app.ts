import { Api, ApiError, type Workshop } from "../api/client";
import { follow } from "../api/events";
import { approvals } from "./approval";
import { wall } from "./cards";
import { drawing } from "./draw";
import { advance, initial, receive, type State } from "./flow";
import { receipt } from "./receipt";
import { hold } from "./takeback";
import { uploader, uploading } from "./upload";

type Saved = { workshop: Workshop; state: State };

function restore(): Saved | undefined {
  try {
    const saved = JSON.parse(sessionStorage.getItem("workshop") ?? "null");
    if (saved?.picturePending) return;
    if (saved?.workshop?.token && saved.workshop.workshop_id && Array.isArray(saved.state?.tiles)) {
      const state: State = saved.state;
      state.pending = state.pending?.filter(p => p.expiresAt > Date.now());
      return saved;
    }
  } catch { /* Storage may be unavailable inside an iframe. */ }
}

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

export function mount(root: HTMLElement) {
  const saved = restore();
  let state = saved?.state ?? initial;
  let stream: AbortController | undefined;
  const page = new AbortController();
  const title = document.createElement("h1");
  title.tabIndex = -1;
  const panel = document.createElement("div");
  const alert = document.createElement("p");
  alert.role = "alert";
  const updates = document.createElement("p");
  updates.role = "status";
  root.replaceChildren(title, panel, updates, alert);

  // Retry only creation. The uploader keeps the prepared drawing in memory.
  class PlainApi extends Api {
    override async open(senderName?: string) {
      let waiting = false;
      // A new drawing needs a new workshop. Let go of the old one, or this tab waits for itself.
      this.workshop = undefined;
      while (!page.signal.aborted) {
        try {
          const workshop = await super.open(senderName);
          page.signal.throwIfAborted();
          if (waiting) {
            updates.textContent = "";
            panel.replaceChildren(uploading());
          }
          return workshop;
        } catch (error) {
          if (page.signal.aborted || !(error instanceof ApiError) ||
              error.status !== 503 || error.error !== "busy") throw error;
          // Only the stable notice is live. The estimate can change on each check.
          panel.textContent = error.fix;
          if (!waiting) updates.textContent = "Workshop busy. Checking every 10 seconds.";
          waiting = true;
          await waitForRetry(page.signal);
        }
      }
      throw page.signal.reason;
    }
  }
  const api = new PlainApi(saved?.workshop);

  function save(picturePending = false) {
    if (page.signal.aborted) return;
    try { sessionStorage.setItem("workshop", JSON.stringify({ workshop: api.workshop, state, picturePending })); }
    catch { /* Continue in memory. */ }
  }

  function fail(error: unknown) {
    if (page.signal.aborted) return;
    alert.textContent = error instanceof ApiError ? error.fix : "Try again.";
    if (error instanceof ApiError && [401, 403].includes(error.status)) {
      stream?.abort();
      prompts.show([]);
      try { sessionStorage.removeItem("workshop"); } catch { /* No session storage. */ }
      const restart = document.createElement("button");
      restart.textContent = "Start over";
      restart.onclick = () => location.reload();
      panel.replaceChildren(restart);
      page.abort();
    }
  }

  const cards = wall();
  const prompts = approvals(api, (request, expired) => {
    if (page.signal.aborted) return;
    alert.textContent = expired ? "This request expired." : "";
    state = { ...state, pending: state.pending?.filter(p => p.request !== request) };
    showCards();
  }, fail);
  const actions = document.createElement("div");
  let attempt = 0;
  let posting = false;
  async function takeBack() {
    const id = ++attempt;
    posting = true;
    try { await api.takeBack(); }
    catch (error) { if (id === attempt && posting) throw error; }
    finally { if (id === attempt) posting = false; }
  }
  const back = hold(async () => {
    back.button.disabled = true;
    alert.textContent = "";
    try {
      const room = await api.receipt();
      if (page.signal.aborted || state.screen !== "cards") return;
      // Take-back works while the helpers are still making cards (granting) and after.
      if (room.state !== "granting" && room.state !== "ready" && room.state !== "failed") {
        alert.textContent = "Try again in a moment.";
        back.button.disabled = false;
        return;
      }
      await takeBack();
      if (state.screen !== "cards" || page.signal.aborted) return;
      state = advance(state, "takeback");
      showCards();
    } catch (error) {
      back.button.disabled = false;
      if (state.screen === "cards") fail(error);
    }
  });

  let stuck = false;
  const again = document.createElement("button");
  again.textContent = "Try again";
  again.onclick = async () => {
    if (posting) return;
    stuck = false;
    alert.textContent = "";
    const previous = state;
    // Keep the receipt status until the first fact of the new attempt.
    state = { ...state, screen: "takeback", ready: false };
    showCards();
    if (!stream || stream.signal.aborted) connect();
    try { await takeBack(); }
    catch (error) { await settle(error, previous); }
  };

  /** The request can end before the take-back does. Offer another try only after the room stops. */
  async function settle(error?: unknown, previous?: State) {
    const id = attempt;
    const going = () => id === attempt && state.screen === "takeback" && !state.ready && !page.signal.aborted;
    while (going()) {
      let room;
      try { room = await api.receipt(); }
      catch (problem) {
        if (problem instanceof ApiError && [401, 403].includes(problem.status)) return fail(problem);
      }
      if (!going()) return;
      if (room?.state === "ready" || room?.state === "failed") {
        posting = false;
        if (previous?.ready && state.after === previous.after) {
          state = { ...previous, screen: "takeback" };
        }
        stuck = true;
        showCards();
        return fail(error);
      }
      await new Promise(resolve => window.setTimeout(resolve, 2000));
    }
  }

  async function showReceipt() {
    stream?.abort();
    alert.textContent = "";
    title.textContent = "Receipt";
    title.focus();
    panel.replaceChildren();
    try {
      const view = await receipt(api, state.tiles, page.signal, state.status, again);
      if (!page.signal.aborted) panel.replaceChildren(view);
    } catch (error) {
      panel.append(open);
      fail(error);
    }
  }

  const open = document.createElement("button");
  open.textContent = "Open receipt";
  open.onclick = () => {
    state = advance(state, "receipt");
    save();
    void showReceipt();
  };

  function showCards() {
    if (!panel.contains(cards.list)) {
      title.textContent = "Your cards";
      title.focus();
      panel.replaceChildren(prompts.list, cards.list, actions);
    }
    cards.show(state.tiles);
    prompts.show(state.screen === "cards" && !state.ready ? state.pending : []);
    if (state.ready) {
      back.cancel();
      if (stuck) alert.textContent = "";
      stuck = false;
      actions.replaceChildren(open);
      stream?.abort();
    } else if (state.screen === "takeback") {
      back.cancel();
      actions.replaceChildren(...stuck ? [again] : []);
    } else if (!actions.contains(back.button)) {
      actions.replaceChildren(back.button, back.hint);
    }
    save();
  }

  function connect() {
    stream?.abort();
    if (state.ready || state.screen === "draw" || page.signal.aborted || !api.workshop) return;
    const { signal } = stream = new AbortController();
    signal.addEventListener("abort", () => { updates.textContent = ""; }, { once: true });
    void follow(api, {
      after: state.after, signal,
      onStall(stalled) {
        updates.textContent = stalled ? "Card updates stopped. Trying again." : "";
      },
      onSkip(after) {
        state = { ...state, after };
        save();
      },
      onEvent(event) {
        if (state.screen === "upload") {
          alert.textContent = "";
          state = advance(state, "grant");
        }
        state = receive(state, event);
        if (state.ready) posting = false;
        showCards();
        // The room can stop even if the request never returns.
        if (event.name === "takeback.committed") void settle();
      },
    }).catch(error => {
      if (signal.aborted) return;
      updates.textContent = "";
      fail(error);
    });
  }

  async function grant() {
    alert.textContent = "";
    panel.replaceChildren(uploading());
    try {
      await api.grant();
    } catch (error) {
      if (state.screen !== "upload" || page.signal.aborted) return;
      const room = error instanceof ApiError && [409, 500].includes(error.status)
        ? await api.receipt().catch(() => undefined) : undefined;
      if (state.screen !== "upload" || page.signal.aborted) return;
      if (room?.state === "new") {
        // The tab closed before the upload arrived. The drawing stays in memory only.
        stream?.abort();
        state = initial;
        save();
        draw();
        return;
      }
      if (!room || room.state === "picture") {
        retryGrant();
        fail(error);
        return;
      }
    }
    if (state.screen !== "upload" || page.signal.aborted) return;
    state = advance(state, "grant");
    showCards();
    connect();
  }

  function retryGrant() {
    const retry = document.createElement("button");
    retry.textContent = "Make cards";
    retry.onclick = grant;
    panel.replaceChildren(retry);
    connect();
  }

  function draw() {
    const upload = uploader(api, () => save(true));
    const { canvas, clear, hint, exportPng } = drawing();
    const make = document.createElement("button");
    make.textContent = "Make cards";
    title.textContent = "Draw your face";
    panel.replaceChildren(canvas, clear, make, hint);
    make.onclick = async () => {
      alert.textContent = "";
      state = advance(state, "upload");
      panel.replaceChildren(uploading());
      try {
        await upload(await exportPng());
        save();
        if (!page.signal.aborted) await grant();
      } catch (error) {
        if (page.signal.aborted) return;
        updates.textContent = "";
        state = initial;
        panel.replaceChildren(canvas, clear, make, hint);
        fail(error);
      }
    };
  }

  if (state.screen === "draw") draw();
  else if (state.screen === "upload") retryGrant();
  else if (state.screen === "receipt") void showReceipt();
  else { showCards(); connect(); void settle(); }

  // An unused workshop can go to the next visitor. Only a tab someone can see keeps it.
  const beat = setInterval(() => {
    if (document.visibilityState === "visible" && api.workshop && state.screen !== "receipt") {
      void api.receipt().catch(() => {});
    }
  }, 45_000);
  page.signal.addEventListener("abort", () => clearInterval(beat), { once: true });

  window.addEventListener("offline", () => stream?.abort(), { signal: page.signal });
  window.addEventListener("online", connect, { signal: page.signal });
  return () => {
    page.abort();
    stream?.abort();
    prompts.show([]);
    back.cancel();
  };
}
