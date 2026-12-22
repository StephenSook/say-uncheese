import { ApiError, type Workshop } from "../api/client";
import { follow, parseEvent, type WorkshopEvent } from "../api/events";
import { wallState } from "../c/card-wall";
import { showSuccessCursor } from "../c/cursor";
import { pillBar } from "../c/pill-bar";
import { createReceipt } from "../c/receipt";
import { startSmoothScroll } from "../c/smooth-scroll";
import { words } from "../c/words";
import { approvals } from "../plain/approval";
import { advance, initial, receive, type Stamp, type State } from "../plain/flow";
import { uploader } from "../plain/upload";
import { WorkshopApi } from "../plain/workshop";
import { art, helperArt } from "./art";
import { cards } from "./cards";
import { drawing } from "./draw";
import { welcome } from "./intro";
import "./app.css";

type Saved = { origin: string; workshop: Workshop; state: State; events?: WorkshopEvent[] };
const screens: State["screen"][] = ["draw", "upload", "cards", "takeback", "receipt"];
// Check every saved label against the flow's Stamp union, including its two plain-only labels.
const stamps = {
  [words.wall.photo]: true, [words.wall.not_made]: true,
  [words.stamp.rebuilt]: true, [words.stamp.not_rebuilt]: true,
  [words.stamp.cut]: true, [words.stamp.refused]: true,
  [words.stamp.not_cut]: true, [words.stamp.not_denied]: true,
  "Not refused": true, "Couldn't check": true,
} satisfies Record<Stamp, true>;

function valid(saved: unknown): saved is Saved {
  if (!saved || typeof saved !== "object") return false;
  const { origin, workshop, state, events } = saved as Partial<Saved>;
  if (origin !== location.origin || typeof workshop?.token !== "string" || !workshop.token.trim() ||
      typeof workshop.workshop_id !== "string" || !workshop.workshop_id.trim()) return false;
  if (!state || !screens.includes(state.screen) || !Number.isSafeInteger(state.after) || state.after < 0 ||
      typeof state.ready !== "boolean" || (state.screen === "receipt" && !state.ready)) return false;
  if (state.pending !== undefined && (!Array.isArray(state.pending) || !state.pending.every(p =>
    typeof p?.request === "string" && /^[A-Za-z0-9_-]{8,64}$/.test(p.request) &&
    typeof p.helper === "string" && Number.isFinite(p.expiresAt)))) return false;
  if (!Array.isArray(state.tiles) || !state.tiles.every(tile =>
    typeof tile?.id === "string" && typeof tile.released === "boolean" &&
    (tile.helper === undefined || typeof tile.helper === "string") &&
    Array.isArray(tile.stamps) && tile.stamps.every(stamp => typeof stamp === "string" && Object.hasOwn(stamps, stamp)))) return false;
  return events === undefined || (Array.isArray(events) && events.every(event => parseEvent(JSON.stringify(event))));
}

export function isFramed(view: Pick<Window, "self" | "top">) {
  try { return view.self !== view.top; }
  catch { return true; }
}

// A sandbox can block the storage getter as well as individual operations.
export function withSession<T>(use: (store: Storage) => T): T | undefined {
  try { return use(window.sessionStorage); }
  catch { return undefined; }
}

function clearWorkshop() {
  withSession(store => store.removeItem("workshop"));
}

function restore(): Saved | undefined {
  const raw = withSession(store => store.getItem("workshop"));
  if (raw == null) return;
  try {
    const saved: unknown = JSON.parse(raw);
    if (valid(saved)) {
      saved.state.pending = saved.state.pending?.filter(p => p.expiresAt > Date.now());
      return saved;
    }
  } catch { /* Discard unreadable visits. */ }
  clearWorkshop();
}

// Keep only the fields the wall needs to replay each card's history.
function wallEvent({ name, time, seq, data }: WorkshopEvent) {
  const { card, helper, template, picture, replaces, reason } = data;
  return { name, time, seq, data: { card, helper, template, picture, replaces, reason } };
}

// Only a clean, empty poll started after the room stopped can rule out a backlog.
class WallApi extends WorkshopApi {
  // Wake settle on the next event or the first confirmed empty poll.
  onProgress?: () => void;

  override async events(after: number, signal: AbortSignal) {
    const quiet = this.onProgress;
    if (!quiet) return super.events(after, signal);
    const body = await super.events(after, signal).catch(error => {
      // An empty 200 can arrive without a body.
      if (!signal.aborted && error instanceof ApiError && error.status === 200) quiet();
      throw error;
    });
    let empty = true;
    return body.pipeThrough(new TransformStream<Uint8Array, Uint8Array>({
      transform(chunk, controller) {
        if (chunk.length) empty = false;
        controller.enqueue(chunk);
      },
      flush() { if (empty && !signal.aborted) quiet(); },
    }));
  }
}

export function mount(root: HTMLElement) {
  const saved = restore();
  let state = saved?.state ?? initial;
  const events = saved?.events ?? [];
  const page = new AbortController();
  const { signal } = page;
  let stream: AbortController | undefined;
  let wall: ReturnType<typeof cards> | undefined;
  let draw: ReturnType<typeof drawing> | undefined;
  let receipt: ReturnType<typeof createReceipt> | undefined;
  let intro: ReturnType<typeof welcome>;
  let cursor: ReturnType<typeof showSuccessCursor> | undefined;
  let photo: string | undefined;
  let attempt = 0;
  let takingBack = 0;
  let resumeRetry: (() => void) | undefined;
  let stuck = false;
  const urls = new Set<string>();
  const main = document.createElement("div");
  main.className = "workshop";
  const bar = document.createElement("header");
  bar.append(art("wordmark"), words.common.brand);
  if (isFramed(window)) {
    const link = document.createElement("a");
    link.href = location.href;
    link.target = "_blank";
    link.rel = "noopener";
    link.textContent = words.judge.fullPage;
    bar.append(link);
  }
  const title = document.createElement("h1");
  title.tabIndex = -1;
  const panel = document.createElement("div");
  panel.className = "panel";
  const alert = document.createElement("p");
  alert.role = "alert";
  main.append(bar, title, panel, alert);
  root.replaceChildren(main);
  const header = pillBar(bar);
  let scroll: ReturnType<typeof startSmoothScroll> | undefined;

  const loading = document.createElement("p");
  loading.role = "status";
  const estimate = document.createElement("p");
  const waiting = document.createElement("div");
  waiting.className = "studio";
  waiting.append(art("helper"), art("table"));
  const api = new WallApi(saved?.workshop, signal, {
    busy(fix, first) {
      // The estimate can change on each check. Only the notice is live.
      estimate.textContent = fix;
      if (first) {
        loading.textContent = words.draw.busy;
        loading.after(estimate);
      }
    },
    available: uploading,
  });

  const prompts = approvals(api, (request, expired) => {
    if (signal.aborted) return;
    alert.textContent = expired ? "This request expired." : "";
    state = { ...state, pending: state.pending?.filter(p => p.request !== request) };
    prompts.show(state.pending);
    save();
  }, fail, helperArt);

  function save() {
    if (signal.aborted) return;
    withSession(store => store.setItem("workshop", JSON.stringify({
      origin: location.origin, workshop: api.workshop, state, events,
    })));
  }

  function clearReceipt() {
    receipt?.destroy();
    receipt = undefined;
    for (const url of urls) URL.revokeObjectURL(url);
    urls.clear();
  }

  function close() {
    if (signal.aborted) return;
    page.abort();
    api.onProgress?.();
    resumeRetry?.();
    prompts.show([]);
    stream?.abort();
    intro?.destroy();
    cursor?.destroy();
    draw?.destroy();
    wall?.destroy();
    clearReceipt();
    if (photo) URL.revokeObjectURL(photo);
    scroll?.destroy();
    header.destroy();
  }

  function action(label: string, run: () => void) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = label;
    button.onclick = run;
    return button;
  }

  function fail(error: unknown) {
    if (signal.aborted) return;
    alert.textContent = error instanceof ApiError && error.status === 0 ? words.common.offline : words.common.retry;
    if (error instanceof ApiError && [401, 403].includes(error.status)) {
      alert.textContent = words.common.expired;
      close();
      clearWorkshop();
      panel.replaceChildren(action(words.common.restart, () => location.reload()));
    }
  }

  async function takeBack() {
    if (!wall || wall.hold.disabled || takingBack || signal.aborted) return;
    const id = ++attempt;
    takingBack = id;
    wall.hold.disabled = true;
    alert.textContent = "";
    try {
      const room = await api.receipt();
      if (signal.aborted || takingBack !== id || state.ready || state.screen === "takeback") return;
      if (room.state !== "granting" && room.state !== "ready" && room.state !== "failed") {
        wall.hold.disabled = false;
        alert.textContent = words.common.retry;
        return;
      }
      await api.takeBack();
      if (takingBack !== id) return;
      if (state.screen === "upload") state = advance(state, "grant");
      if (signal.aborted || state.screen !== "cards" || state.ready) return;
      state = advance(state, "takeback");
      showCards();
    } catch (error) {
      if (signal.aborted || takingBack !== id || state.ready) return;
      if (state.screen !== "cards" && state.screen !== "upload") return;
      wall.hold.disabled = false;
      fail(error);
    } finally {
      if (takingBack === id) takingBack = 0;
    }
  }

  /** The request can end before the take-back does. Offer another try only after the room stops. */
  async function settle(error?: unknown, before?: State) {
    const id = attempt;
    const going = () => id === attempt && !signal.aborted && state.screen === "takeback" && !state.ready;
    if (before && going()) fail(error);
    let lost: ApiError | undefined;
    while (going()) {
      const room = await api.receipt().catch((problem: unknown) => {
        // No later check can succeed without a session.
        if (problem instanceof ApiError && [401, 403].includes(problem.status)) lost = problem;
        return undefined;
      });
      if (!going()) return;
      if (lost) return fail(lost);
      if (room?.state === "ready" || room?.state === "failed") {
        if (before?.ready && state.after === before.after) {
          // Give queued events a chance, but keep listening if the poll takes too long.
          const timedOut = await new Promise<boolean>(resolve => {
            const timer = window.setTimeout(() => resolve(true), 3000);
            api.onProgress = () => {
              window.clearTimeout(timer);
              resolve(false);
            };
          });
          api.onProgress = undefined;
          if (!going()) return;
          if (state.after === before.after) {
            state = { ...before, screen: "takeback" };
            stuck = timedOut;
            return showCards();
          }
        }
        takingBack = 0;
        stuck = true;
        showCards();
        alert.textContent = words.receipt.incomplete;
        return;
      }
      await new Promise(resolve => window.setTimeout(resolve, 2000));
    }
  }

  async function retry() {
    if (takingBack || signal.aborted) return;
    const source = wall;
    const id = ++attempt;
    takingBack = id;
    alert.textContent = "";
    try {
      // Read the failed rebuild's receipt on the old stream. Some attempts end without one.
      if (!state.ready && state.tiles.some(tile => tile.stamps.includes(words.stamp.not_rebuilt))) {
        await new Promise<void>(resolve => {
          const timer = window.setTimeout(resolve, 3000);
          resumeRetry = () => {
            window.clearTimeout(timer);
            resolve();
          };
        });
        resumeRetry = undefined;
        if (signal.aborted || wall !== source || takingBack !== id) return;
      }
      const latest = await api.receipt();
      if (signal.aborted || wall !== source || takingBack !== id) return;
      if (latest.state !== "ready" && latest.state !== "failed") {
        if (state.ready) await open();
        return;
      }
      // Follow the events first: each step arrives while the request still runs.
      const before = state;
      clearReceipt();
      stuck = false;
      state = { ...state, ready: false, screen: "takeback" };
      showCards();
      connect();
      await api.takeBack().catch(error => {
        if (takingBack === id) return settle(error, before);
      });
    } catch (error) {
      if (takingBack === id) fail(error);
    } finally {
      if (takingBack === id) takingBack = 0;
    }
  }

  async function open() {
    if (signal.aborted || !state.ready) return;
    state = advance(state, "receipt");
    save();
    stream?.abort();
    wall?.destroy();
    wall = undefined;
    clearReceipt();
    main.dataset.screen = "receipt";
    title.textContent = words.receipt.title;
    title.focus();
    alert.textContent = "";
    panel.replaceChildren();
    try {
      const result = await api.receipt();
      if (signal.aborted) return;
      receipt = createReceipt(panel, result, { onRetry: retry, helpers: wallState(events).helpers });
      const links = document.createElement("div");
      links.className = "actions";
      panel.append(links);
      let failed = false;
      for (const [index, tile] of state.tiles.entries()) {
        if (!tile.released) continue;
        const slot = document.createComment("");
        links.append(slot);
        void api.card(tile.id).then(blob => {
          if (signal.aborted || !panel.contains(links)) return;
          const link = document.createElement("a");
          link.href = URL.createObjectURL(blob);
          urls.add(link.href);
          link.target = "_blank";
          link.rel = "noopener";
          link.textContent = words.receipt.card + " " + (index + 1);
          slot.replaceWith(link);
        }).catch(error => {
          slot.remove();
          if (signal.aborted || !panel.contains(links)) return;
          // One way back is enough, however many downloads fail.
          if (!failed) panel.append(action(words.receipt.open, open));
          failed = true;
          fail(error);
        });
      }
    } catch (error) {
      if (signal.aborted || state.screen !== "receipt") return;
      panel.append(action(words.receipt.open, open));
      fail(error);
    }
  }

  function showCards(event?: WorkshopEvent) {
    if (state.screen !== "upload") makeAgain.remove();
    if (!wall) {
      draw?.destroy();
      draw = undefined;
      main.dataset.screen = "cards";
      title.textContent = words.wall.cards;
      title.focus();
      panel.replaceChildren(prompts.list);
      wall = cards(panel, { takeBack, retry, open, load: card => api.card(card), receipt: () => api.receipt() });
    }
    prompts.show(state.screen === "cards" && !state.ready ? state.pending : []);
    const hadHold = wall.hold.isConnected;
    wall.show(state, events, event, stuck);
    if (hadHold && !wall.hold.isConnected && document.activeElement === document.body) title.focus();
    if (state.ready && !stuck) stream?.abort();
    save();
  }

  function connect() {
    stream?.abort();
    if (signal.aborted || !api.workshop || (state.ready && !stuck) || state.screen === "draw" || state.screen === "receipt") return;
    const controller = stream = new AbortController();
    const updates = document.createElement("div");
    updates.role = "status";
    panel.before(updates);
    controller.signal.addEventListener("abort", () => updates.remove(), { once: true });
    void follow(api, {
      after: state.after, signal: controller.signal,
      onStall(stalled) {
        updates.textContent = stalled ? words.wall.broken + ". " + words.wall.retrying : "";
      },
      onSkip(after) {
        api.onProgress?.();
        state = { ...state, after };
        save();
      },
      onEvent(event) {
        api.onProgress?.();
        // A late event supersedes the earlier receipt shown after the timeout.
        if (state.ready && stuck) {
          state = { ...state, ready: false };
          stuck = false;
          alert.textContent = "";
        }
        if (state.screen === "upload") {
          state = advance(state, "grant");
          alert.textContent = "";
        }
        state = receive(state, event);
        events.push(wallEvent(event));
        if (event.name === "takeback.committed") {
          cursor = showSuccessCursor();
          alert.textContent = "";
          void settle();
        }
        if (state.ready) {
          if (resumeRetry) resumeRetry();
          else takingBack = 0;
          stuck = false;
          alert.textContent = "";
        }
        showCards(event);
      },
    }).catch(error => {
      if (controller.signal.aborted) return;
      controller.abort();
      fail(error);
    });
  }

  function uploading() {
    main.dataset.screen = "upload";
    alert.textContent = "";
    loading.textContent = words.draw.making;
    panel.replaceChildren(loading, waiting);
  }

  const makeAgain = action(words.draw.make, grant);

  async function checkRoom() {
    const room = await api.receipt().catch(() => undefined);
    if (signal.aborted || state.ready) return;
    if (state.screen === "upload" && wall &&
        (room?.state === "granting" || room?.state === "ready" || room?.state === "failed")) {
      state = advance(state, "grant");
      alert.textContent = "";
      showCards();
    }
    if (state.screen === "cards" && room?.state === "failed") wall?.failedStart();
  }

  function retryGrant() {
    wall?.awaitGrant();
    panel.append(makeAgain);
    void checkRoom();
  }

  async function grant() {
    if (signal.aborted) return;
    makeAgain.remove();
    alert.textContent = "";
    if (!wall) showCards();
    connect();
    try {
      await api.grant();
      if (signal.aborted || state.screen !== "upload") return;
      state = advance(state, "grant");
      showCards();
    } catch (error) {
      if (signal.aborted || state.screen !== "upload") return;
      fail(error);
      if (!signal.aborted) retryGrant();
    }
  }

  const upload = uploader(api, () => signal.throwIfAborted());

  async function make() {
    if (!draw || signal.aborted || state.screen !== "draw") return;
    const content = [...panel.children];
    state = advance(state, "upload");
    uploading();
    try {
      const png = await draw.exportPng();
      if (signal.aborted) return;
      await upload(png);
      if (signal.aborted) return;
      save();
      photo = URL.createObjectURL(png);
      panel.style.setProperty("--sticker-photo", 'url("' + photo + '")');
      draw.destroy();
      draw = undefined;
      await grant();
    } catch (error) {
      if (signal.aborted) return;
      state = initial;
      main.dataset.screen = "draw";
      panel.replaceChildren(...content);
      fail(error);
    }
  }

  try {
    scroll = startSmoothScroll();
    if (state.screen === "draw") {
      main.dataset.screen = "draw";
      draw = drawing(title, panel, make);
      intro = welcome(main, title);
    } else if (state.screen === "receipt") void open();
    else {
      showCards();
      if (state.screen === "upload") retryGrant();
      connect();
      if (state.screen === "takeback") void settle();
    }
    const checkIn = window.setInterval(() => {
      if (document.visibilityState !== "visible" || !api.workshop || state.screen === "receipt") return;
      void checkRoom();
    }, 45_000);
    signal.addEventListener("abort", () => window.clearInterval(checkIn), { once: true });
    window.addEventListener("offline", () => stream?.abort(), { signal });
    window.addEventListener("online", connect, { signal });
    return close;
  } catch (error) {
    close();
    throw error;
  }
}
