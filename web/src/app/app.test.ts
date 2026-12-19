import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { durations } from "../base/tokens.gen";
import { advance, initial } from "../plain/flow";
import type { WorkshopEvent } from "../api/events";

const smooth = vi.hoisted(() => vi.fn());
vi.mock("lenis", () => ({ default: class {
  constructor() { smooth(); }
  stop() {}
  start() {}
  destroy() {}
} }));
vi.mock("../base/fonts", () => ({}));

const root = document.createElement("main");
const tick = () => vi.advanceTimersByTimeAsync(1);
const button = (name: string) => [...root.querySelectorAll("button")].find(b => b.textContent?.trim() === name)!;
const stamp = (name: string) => root.querySelectorAll('[data-stamp="' + name + '"]');
const workshop = { workshop_id: "w".repeat(16), token: crypto.randomUUID() };
const cards = advance(advance(initial, "upload"), "grant");
let reduce = true;

beforeEach(() => {
  vi.resetModules();
  vi.useFakeTimers();
  smooth.mockClear();
  document.body.replaceChildren(root);
  sessionStorage.clear();
  history.replaceState(null, "", "/");
  reduce = true;
  vi.stubGlobal("matchMedia", (q: string) => Object.assign(new EventTarget(), {
    matches: q.includes("reduced-motion") ? reduce : true,
  }));
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({
    fillRect: vi.fn(),
  } as unknown as CanvasRenderingContext2D);
  vi.stubGlobal("fetch", vi.fn(async () => new Response(null, { status: 503 })));
});

afterEach(async () => {
  window.dispatchEvent(new Event("pagehide"));
  await tick();
  sessionStorage.clear();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

async function visit(path = "/") {
  history.replaceState(null, "", path);
  await import("../main");
  await tick();
}

function controls() {
  const all = [...root.querySelectorAll<HTMLElement>("*")].filter(el =>
    el.onclick || el.tabIndex >= 0 || el.matches("a,button,canvas,input,select,textarea,[role=button],[role=link]"));
  expect(all.length).toBeGreaterThan(0);
  for (const el of all) {
    expect(el.matches("button,a[href],canvas[aria-label][tabindex='0']")).toBe(true);
    expect(el.getAttribute("aria-label") || el.textContent?.trim()).toBeTruthy();
  }
}

test("default to the designed drawing with native controls and optional art fallbacks", async () => {
  await visit();
  expect(root.querySelector(".pill-bar [data-art=wordmark] svg")).toBeTruthy();
  expect(root.querySelector('canvas.draw-canvas[aria-label="Draw your face"]')).toBeTruthy();
  expect(root.querySelector(".boil-ink")).toBeTruthy();
  expect(button("Make cards").classList.contains("snow-button")).toBe(true);
  expect(button("Clear")).toBeTruthy();
  expect(root.querySelector("[data-art=helper] svg")).toBeTruthy();
  expect(root.querySelector("[data-art=table] svg")).toBeTruthy();
  expect(root.querySelector(".postmark-loader")).toBeNull();
  expect(smooth).not.toHaveBeenCalled();
  controls();
});

test("use plain only on explicit opt-in", async () => {
  await visit("/?plain=0");
  expect(root.querySelector(".draw-canvas")).toBeTruthy();
  window.dispatchEvent(new Event("pagehide"));
  vi.resetModules();
  await visit("/?plain=1");
  expect(root.querySelector('canvas[aria-label="Draw your face"]')).toBeTruthy();
  expect(root.querySelector(".draw-canvas,.pill-bar")).toBeNull();
});

test("recover a designed mount error with the plain drawing and clean up", async () => {
  const draw = vi.spyOn(await import("../c/draw-canvas"), "drawCanvas").mockImplementation(() => { throw Error(); });
  await visit();
  expect(draw).toHaveBeenCalledOnce();
  expect(root.querySelector('canvas[aria-label="Draw your face"]')).toBeTruthy();
  expect(root.querySelector(".pill-bar,.draw-canvas")).toBeNull();
  expect(button("Make cards")).toBeTruthy();
});

test("skip during a stalled font download and remember the visit", async () => {
  reduce = false;
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 0, 200, 200));
  await visit();
  expect(root.querySelector(".postmark-loader")).toBeTruthy();
  expect(fetch).toHaveBeenCalledWith(expect.stringContaining(".woff2"), expect.anything());
  expect(smooth).toHaveBeenCalledOnce();
  button("Skip").click();
  expect(document.activeElement).toBe(root.querySelector("h1"));
  window.dispatchEvent(new Event("pagehide"));
  vi.resetModules();
  await visit();
  expect(root.querySelector(".postmark-loader")).toBeNull();
  expect(root.querySelector(".draw-canvas")).toBeTruthy();
});

const tile = { id: "c1", released: false, stamps: [] };
const event = { seq: 1, name: "grant.loaded", time: new Date().toISOString() };
test.each([
  ["empty token", { workshop: { ...workshop, token: "" } }],
  ["non-string token", { workshop: { ...workshop, token: true } }],
  ["empty workshop ID", { workshop: { ...workshop, workshop_id: "" } }],
  ["non-string workshop ID", { workshop: { ...workshop, workshop_id: 1 } }],
  ["unknown screen", { state: { ...cards, screen: "other" } }],
  ["negative cursor", { state: { ...cards, after: -1 } }],
  ["fractional cursor", { state: { ...cards, after: 0.5 } }],
  ["unsafe cursor", { state: { ...cards, after: Number.MAX_SAFE_INTEGER + 1 } }],
  ["missing tiles", { state: { ...cards, tiles: undefined } }],
  ["missing stamps", { state: { ...cards, tiles: [{ id: tile.id, released: false }] } }],
  ["unknown stamp", { state: { ...cards, tiles: [{ ...tile, stamps: ["other"] }] } }],
  ["invalid tile ID", { state: { ...cards, tiles: [{ ...tile, id: 1 }] } }],
  ["invalid release flag", { state: { ...cards, tiles: [{ ...tile, released: "false" }] } }],
  ["invalid helper", { state: { ...cards, tiles: [{ ...tile, helper: {} }] } }],
  ["non-array events", { events: {} }],
  ["missing event data", { events: [event] }],
  ["unknown event", { events: [{ ...event, name: "other", data: {} }] }],
  ["invalid event time", { events: [{ ...event, time: "bad", data: {} }] }],
  ["unready receipt", { state: { ...cards, screen: "receipt" } }],
  ["missing ready flag", { state: { ...cards, screen: "receipt", ready: undefined } }],
  ["non-boolean ready flag", { state: { ...cards, screen: "receipt", ready: "true" } }],
  ["different origin", { origin: "https://other.invalid" }],
  ["missing origin", { origin: undefined }],
] as const)("clear the saved workshop and start fresh for %s", async (_, patch) => {
  sessionStorage.setItem("workshop", JSON.stringify({ origin: location.origin, workshop, state: cards, ...patch }));
  await visit();
  expect(root.querySelector(".workshop[data-screen=draw] .draw-canvas")).toBeTruthy();
  expect(sessionStorage.getItem("workshop") === null).toBe(true);
});

test("clear invalid workshop JSON", async () => {
  sessionStorage.setItem("workshop", "{");
  await visit();
  expect(root.querySelector(".draw-canvas")).toBeTruthy();
  expect(sessionStorage.getItem("workshop") === null).toBe(true);
});

async function stream(state = cards) {
  sessionStorage.setItem("workshop", JSON.stringify({ origin: location.origin, workshop, state }));
  const { Api } = await import("../api/client");
  let pipe!: ReadableStreamDefaultController<Uint8Array>;
  const events = vi.spyOn(Api.prototype, "events").mockImplementation(async () =>
    new ReadableStream({ start(c) { pipe = c; } }));
  let seq = state.after;
  async function send(name: WorkshopEvent["name"], data: WorkshopEvent["data"] = {}) {
    const event = { seq: ++seq, name, time: new Date().toISOString(), data };
    pipe.enqueue(new TextEncoder().encode(JSON.stringify(event) + "\n"));
    await tick();
  }
  return { send, events, Api };
}

const queue = (card: string, picture = true) => ({ card, picture, helper: "printer", template: "foil" });

test("save the current origin when the workshop advances", async () => {
  const { send } = await stream();
  await visit();
  await send("card.queued", queue("c1"));
  expect(JSON.parse(sessionStorage.getItem("workshop")!).origin).toBe(location.origin);
});

test("announce the wait after grant and offer the hold only once a card arrives", async () => {
  const { send, Api } = await stream(advance(initial, "upload"));
  vi.spyOn(Api.prototype, "grant").mockResolvedValue({});
  await visit();
  button("Make cards").click();
  await tick();
  expect(root.querySelector('[data-screen=cards]')).toBeTruthy();
  expect.soft(root.querySelector(".hold-button")).toBeNull();
  expect.soft(root.querySelector('output[aria-live=polite]')?.textContent).toBe("Making cards...");
  await send("grant.loaded");
  expect(root.querySelector(".hold-button")).toBeNull();
  await send("card.queued", queue("c1"));
  expect(root.textContent).not.toContain("Making cards...");
  expect(button("Hold to take it back")).toBeTruthy();
});

test("focus the cards heading when the keyboard hold completes", async () => {
  const { send, Api } = await stream();
  vi.spyOn(Api.prototype, "takeBack").mockResolvedValue({});
  await visit();
  await send("card.queued", queue("c1"));
  const hold = button("Hold to take it back");
  hold.focus();
  expect(document.activeElement).toBe(hold);
  hold.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter" }));
  await vi.advanceTimersByTimeAsync(durations.holdConfirm);
  expect(hold.isConnected).toBe(false);
  expect(document.activeElement).toBe(root.querySelector("h1[tabindex='-1']"));
});

test.each([queue("c1"), { card_id: "c1" }])("show the failure reason as text on the right tile for %o", async data => {
  const { send } = await stream();
  await visit();
  await send("card.queued", queue("c2"));
  await send("card.queued", data);
  await send("card.made", { card: "c1" });
  await send("takeback.committed");
  await send("card.not_rebuilt", { replaces: "c1", card: "c3", reason: "render_failed_<b>" });
  const failed = root.querySelector("[data-card=c1]")!;
  expect(failed.textContent).toContain("render failed <b>");
  expect(failed.querySelector("b")).toBeNull();
  expect(root.querySelector("[data-card=c2]")?.textContent).not.toContain("render failed");
  await send("card.rebuilt", { replaces: "c1", card: "c4" });
  expect(root.textContent).not.toContain("render failed");
});

test("peel on commit and sweep only the rebuilt tile, never a sent or non-photo card", async () => {
  reduce = false;
  const { send, Api } = await stream();
  const post = vi.spyOn(Api.prototype, "takeBack").mockResolvedValue({});
  await visit();
  for (const card of ["c1", "c2", "c3"]) await send("card.queued", queue(card, card !== "c3"));
  expect(root.querySelector(".sticker")).toBeNull();
  for (const card of ["c1", "c2", "c3"]) await send("card.made", { card });
  expect(root.querySelectorAll(".sticker")).toHaveLength(2);
  await send("card.released", { card: "c1" });
  expect(root.textContent).toContain("Already sent");
  const hold = button("Hold to take it back");
  hold.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter" }));
  await vi.advanceTimersByTimeAsync(durations.holdConfirm);
  expect(post).toHaveBeenCalledOnce();
  expect(root.querySelector(".peeling,.rebuild-cover")).toBeNull();
  expect(document.documentElement.hasAttribute("data-cursor-success")).toBe(false);
  await send("takeback.committed");
  expect(document.documentElement.hasAttribute("data-cursor-success")).toBe(true);
  expect(root.querySelectorAll(".peeling")).toHaveLength(1);
  expect(root.querySelector("[data-card=c2] .peeling")).toBeTruthy();
  await send("download.cut", { helper: "printer" });
  await send("card.rebuilt", { card: "c5", replaces: "c1" });
  expect(root.querySelector(".rebuild-cover")).toBeNull();
  expect(stamp("Rebuilt")).toHaveLength(0);
  await send("card.rebuilt", { card: "c6", replaces: "c2" });
  expect(root.querySelectorAll(".rebuild-cover")).toHaveLength(1);
  expect(root.querySelector("[data-card=c2] .rebuild-cover")).toBeTruthy();
  expect(stamp("Rebuilt")).toHaveLength(1);
  await vi.advanceTimersByTimeAsync(durations.rebuildWave);
  expect(root.querySelector("[data-card=c6] [data-art=filler] svg")).toBeTruthy();
  expect(root.querySelector("[data-card=c1] .sticker")).toBeTruthy();
  expect(root.querySelectorAll("li")).toHaveLength(3);
});

test("resume at the saved cursor without replaying effects or losing a failed tile's retry", async () => {
  reduce = false;
  const { send, events, Api } = await stream();
  const retry = vi.spyOn(Api.prototype, "takeBack").mockResolvedValue({});
  vi.spyOn(Api.prototype, "receipt").mockResolvedValue({ state: "failed", takeback: "incomplete" });
  await visit();
  await send("card.queued", queue("c1"));
  await send("card.made", { card: "c1" });
  window.dispatchEvent(new Event("offline"));
  window.dispatchEvent(new Event("online"));
  await tick();
  expect(events.mock.calls.map(([n]) => n)).toEqual([0, 2]);
  await send("takeback.committed");
  await send("card.not_rebuilt", { replaces: "c1", card: "c2" });
  await send("receipt.ready", { status: "incomplete" });
  expect(stamp("Not rebuilt yet")).toHaveLength(1);
  expect(root.querySelector(".rebuild-cover")).toBeNull();
  controls();
  button("Try again").click();
  await tick();
  expect(retry).toHaveBeenCalledOnce();
  expect(events.mock.calls.at(-1)?.[0]).toBe(5);
  await send("card.rebuilt", { replaces: "c1", card: "c3" });
  expect(stamp("Rebuilt")).toHaveLength(1);
  expect(button("Try again")).toBeUndefined();
  window.dispatchEvent(new Event("pagehide"));
  vi.resetModules();
  const next = await import("../api/client");
  const resume = vi.spyOn(next.Api.prototype, "events").mockResolvedValue(new ReadableStream());
  await visit();
  expect(resume.mock.calls[0]?.[0]).toBe(6);
  expect(root.querySelector("[data-card=c3]")).toBeTruthy();
  expect(root.querySelector(".rebuild-cover,.peeling,.landing")).toBeNull();
});

test("reduced motion keeps the scripted flow, stamp order, removal count and private links", async () => {
  const { send, Api } = await stream();
  vi.spyOn(Api.prototype, "receipt").mockResolvedValue({ totals: { rebuilt: 2, already_sent: 1 } });
  const card = vi.spyOn(Api.prototype, "card").mockResolvedValue(new Blob());
  vi.spyOn(URL, "createObjectURL").mockImplementation(() => "blob:card-" + crypto.randomUUID());
  const revoke = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
  const added: string[] = [];
  const audit = new MutationObserver(records => {
    for (const record of records) for (const el of record.addedNodes) {
      if (el instanceof HTMLElement && el.dataset.stamp) added.push(el.dataset.stamp);
    }
  });
  audit.observe(root, { childList: true, subtree: true });
  await visit();
  const cards = ["star", "tree", "bell"];
  for (const card_id of cards) {
    for (const name of ["card.queued", "card.fetching", "card.made", "card.released"] as const) {
      await send(name, { card_id, helper: "printer" });
    }
  }
  expect(root.querySelectorAll(".card-wall li")).toHaveLength(3);
  expect(stamp("Has your photo")).toHaveLength(3);
  controls();
  await send("takeback.committed");
  for (const name of ["download.cut", "fetch.denied", "regrant.refused"] as const) {
    await send(name, { helper: "printer", card_id: cards[0] });
  }
  for (const card_id of cards.slice(0, 2)) await send("card.rebuilt", { card_id, helper: "printer" });
  await send("receipt.ready");
  audit.disconnect();
  expect(added).toEqual(["Has your photo", "Has your photo", "Has your photo",
    "Stopped by OpenShell", "Refused", "Rebuilt", "Rebuilt"]);
  expect(stamp("Has your photo")).toHaveLength(1);
  expect(root.querySelectorAll(".sticker")).toHaveLength(1);
  expect(root.querySelector(".rebuild-cover,.landing,.peeling,.postmark-loader")).toBeNull();
  expect(smooth).not.toHaveBeenCalled();
  expect(root.querySelector("output")?.textContent).toContain("2");
  button("Open receipt").click();
  await tick();
  expect(root.querySelector(".card-receipt")?.textContent).toContain("rebuilt 2");
  expect(root.textContent).toContain("already sent 1");
  expect(card.mock.calls.map(([id]) => id)).toEqual(cards);
  expect(root.querySelectorAll("a[href^='blob:card-']")).toHaveLength(3);
  expect(root.querySelector("a")?.textContent).toBe("Open card 1");
  controls();
  window.dispatchEvent(new Event("pagehide"));
  expect(revoke).toHaveBeenCalledTimes(3);
});

test("upload the canvas, recover from a failed grant and replay the recorded workshop", async () => {
  const { Api, ApiError } = await import("../api/client");
  const png = await import("../api/png");
  const picture = new Blob([], { type: "image/png" });
  vi.spyOn(png, "canvasPng").mockResolvedValue(picture);
  vi.spyOn(png, "preparePng").mockResolvedValue(picture);
  vi.spyOn(Api.prototype, "open").mockImplementation(async function (this: InstanceType<typeof Api>) {
    return this.workshop = workshop;
  });
  const put = vi.spyOn(Api.prototype, "putPicture").mockResolvedValue({ asset_id: "drawing" });
  const grant = vi.spyOn(Api.prototype, "grant").mockRejectedValueOnce(new ApiError(503, "busy", "Try again"))
    .mockResolvedValue({});
  const log = (await import("./scripted.ndjson?raw")).default;
  vi.spyOn(Api.prototype, "events").mockResolvedValueOnce(new ReadableStream())
    .mockResolvedValueOnce(new Response(log).body!);
  vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:drawing");
  await visit();
  button("Make cards").click();
  await tick();
  expect(root.querySelector('[role=alert]')?.textContent).toContain("Try again");
  button("Make cards").click();
  await tick();
  expect(put).toHaveBeenCalledExactlyOnceWith(picture);
  expect(grant).toHaveBeenCalledTimes(2);
  expect(root.querySelectorAll(".card-wall li")).toHaveLength(3);
  expect(stamp("Rebuilt")).toHaveLength(2);
  expect(root.querySelector(".sticker")).toBeTruthy();
  expect(button("Open receipt")).toBeTruthy();
});

test("finish loading before the dive, then Escape restores focus and cancels work", async () => {
  reduce = false;
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 0, 200, 200));
  const loaded = vi.fn(async () => ({}));
  vi.stubGlobal("FontFace", class { load = loaded; });
  vi.stubGlobal("fetch", vi.fn(async () => new Response(Uint8Array.of(1, 2))));
  await visit();
  expect(loaded).toHaveBeenCalled();
  expect(root.querySelector(".window-dive")).toBeTruthy();
  expect(root.querySelector("h1")?.closest("[inert]")).toBeTruthy();
  window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
  expect(document.activeElement).toBe(root.querySelector("h1"));
  expect(root.querySelector(".window-dive,[inert]")).toBeNull();
  window.dispatchEvent(new Event("pagehide"));
  await tick();
  expect(vi.getTimerCount()).toBe(0);
});

test("restore the full ledger without opening a new stream", async () => {
  const { Api, events } = await stream({ ...cards, ready: true, screen: "receipt" });
  vi.spyOn(Api.prototype, "receipt").mockResolvedValue({
    N: 1, K: 1, F: 0, pending: 0, unverified: 0, S: 0, takeback: "complete",
  });
  await visit();
  expect(root.querySelector(".card-receipt h2")?.textContent).toBe("Taken back");
  expect(root.querySelectorAll("dd")).toHaveLength(4);
  expect(events).not.toHaveBeenCalled();
});

test("respect the picture flag and replacement ID even without a template", async () => {
  reduce = false;
  const { send } = await stream();
  await visit();
  for (const card_id of ["sent", "mine", "blank"]) {
    await send("card.queued", { card_id, picture: card_id !== "blank" });
    await send("card.made", { card_id });
  }
  await send("card.released", { card_id: "sent" });
  expect(stamp("Has your photo")).toHaveLength(2);
  expect(root.querySelector("[data-card=blank] .sticker")).toBeNull();
  await send("takeback.committed");
  expect(root.querySelectorAll(".peeling")).toHaveLength(1);
  await send("card.rebuilt", { card_id: "clean", replaces: "mine" });
  expect(root.querySelector("[data-card=mine] .rebuild-cover")).toBeTruthy();
  await send("card.rebuilt", { card_id: "sent" });
  expect(root.querySelector("[data-card=sent] .rebuild-cover")).toBeNull();
  expect(root.querySelectorAll("li")).toHaveLength(3);
  expect(stamp("Rebuilt")).toHaveLength(1);
});

test("a pending retry cannot displace an opened receipt", async () => {
  const { send, Api } = await stream();
  let finish!: () => void;
  vi.spyOn(Api.prototype, "takeBack").mockImplementation(() =>
    new Promise(resolve => { finish = () => resolve({}); }));
  vi.spyOn(Api.prototype, "receipt").mockResolvedValue({
    state: "failed", takeback: "incomplete", N: 1, K: 0, F: 1, pending: 0, unverified: 0,
  });
  await visit();
  await send("card.queued", queue("c1"));
  await send("takeback.committed");
  await send("card.not_rebuilt", { card: "c2", replaces: "c1" });
  await send("receipt.ready");
  button("Try again").click();
  await tick();
  button("Open receipt").click();
  await tick();
  expect(root.querySelector(".card-receipt")).toBeTruthy();
  finish();
  await tick();
  expect(root.querySelector(".card-receipt")).toBeTruthy();
  expect(root.querySelector(".card-wall")).toBeNull();
});

test("clear an expired session and offer a local restart message", async () => {
  const { events } = await stream();
  const { ApiError } = await import("../api/client");
  events.mockRejectedValue(new ApiError(401, "session", "Server detail"));
  await visit();
  expect(root.querySelector("[role=alert]")?.textContent).toBe("Session expired");
  expect(root.textContent).not.toContain("Server detail");
  expect(button("Start over")).toBeTruthy();
  expect(sessionStorage.getItem("workshop")).toBeNull();
  expect(root.querySelector(".card-wall,.hold-button")).toBeNull();
});
