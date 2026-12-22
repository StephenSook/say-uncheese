import { Blob as NodeBlob } from "node:buffer";
import { webcrypto } from "node:crypto";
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

test("only a frame needs a full page link, even when reading top throws", async () => {
  const { isFramed } = await import("./app");
  expect(isFramed(window)).toBe(false);
  const frame = document.createElement("iframe");
  root.append(frame);
  expect(isFramed(frame.contentWindow!)).toBe(true);
  expect(isFramed({ self: window, get top(): never { throw new Error("blocked"); } })).toBe(true);
});

test("session access tolerates both a blocked getter and a failed write", async () => {
  const { withSession } = await import("./app");
  withSession(store => store.setItem("workshop", "saved"));
  expect(withSession(store => store.getItem("workshop"))).toBe("saved");
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new Error("full"); });
  expect(withSession(store => store.setItem("workshop", "new"))).toBeUndefined();
  withSession(store => store.removeItem("workshop"));
  expect(sessionStorage.getItem("workshop")).toBeNull();
  const denied = vi.spyOn(window, "sessionStorage", "get").mockImplementation(() => {
    throw new DOMException("blocked", "SecurityError");
  });
  try {
    expect(withSession(store => store.getItem("workshop"))).toBeUndefined();
    expect(denied).toHaveBeenCalled();
  } finally { denied.mockRestore(); }
});

test("a framed visit keeps its full address and shows the usual error when it cannot start", async () => {
  vi.stubGlobal("self", {});
  const denied = vi.spyOn(window, "sessionStorage", "get").mockImplementation(() => {
    throw new DOMException("blocked", "SecurityError");
  });
  try {
    const { open, ApiError } = await drawingSession();
    open.mockRejectedValueOnce(new ApiError(0, "network", ""));
    expect(root.querySelector(".draw-canvas")).toBeTruthy();
    button("Make cards").click();
    await tick();
    expect(root.querySelector("[role=alert]")?.textContent).toBe("Check your connection");
    const links = root.querySelectorAll("header a");
    expect(links).toHaveLength(1);
    expect(links[0]?.textContent).toBe("Open full page");
    expect(links[0]?.getAttribute("href")).toBe(location.href);
    expect(links[0]?.getAttribute("target")).toBe("_blank");
    expect(links[0]?.getAttribute("rel")).toBe("noopener");
  } finally { denied.mockRestore(); }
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
  ["object stamp", { state: { ...cards, tiles: [{ ...tile, stamps: [["Rebuilt"]] }] } }],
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

const queue = (card: string, picture = true, helper = "helper-1") => ({ card, picture, helper, template: "foil-v1" });

test.each([
  ["helper-2", "penguin"],
  ["helper-99", "helper"],
])("show the character for %s on its made card", async (helper, character) => {
  const { send } = await stream();
  await visit();
  await send("card.queued", queue("c1", true, helper));
  await send("card.made", { card: "c1", helper });
  const face = root.querySelector("[data-card=c1] .card-face")!;
  expect(face.querySelector('[data-art="' + character + '"][aria-hidden=true] svg path')).toBeTruthy();
});

test("show the reindeer beside helper-3's access request", async () => {
  const { send } = await stream();
  await visit();
  await send("access.requested", { helper: "helper-3", request: "draft-helper-3" });
  const group = root.querySelector('[role=group][aria-label="helper-3 wants to fetch your picture"]')!;
  expect(group.querySelector("[data-art=reindeer][aria-hidden=true] svg path")).toBeTruthy();
});

test("leave a card without a helper unmarked", async () => {
  const { send } = await stream();
  await visit();
  await send("card.made", { card: "c1" });
  const face = root.querySelector("[data-card=c1] .card-face")!;
  expect(face.querySelector(".card-art")).toBeTruthy();
  expect(face.querySelector("[data-art]:not(.card-art)")).toBeNull();
});

test("check in every 45 seconds only while visible and stop on pagehide", async () => {
  const { Api } = await stream();
  const receipt = vi.spyOn(Api.prototype, "receipt").mockRejectedValue(new Error("offline"));
  const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
  await visit();
  await vi.advanceTimersByTimeAsync(44_998); // visit already advanced the clock by a millisecond.
  expect(receipt).not.toHaveBeenCalled();
  await tick();
  expect(receipt).toHaveBeenCalledOnce();
  await vi.advanceTimersByTimeAsync(45_000);
  expect(receipt).toHaveBeenCalledTimes(2);
  expect(root.querySelector("[role=alert]")?.textContent).toBe("");
  visibility.mockReturnValue("hidden");
  await vi.advanceTimersByTimeAsync(90_000);
  expect(receipt).toHaveBeenCalledTimes(2);
  visibility.mockReturnValue("visible");
  await vi.advanceTimersByTimeAsync(45_000);
  expect(receipt).toHaveBeenCalledTimes(3);
  window.dispatchEvent(new Event("pagehide"));
  await vi.advanceTimersByTimeAsync(90_000);
  expect(receipt).toHaveBeenCalledTimes(3);
});

test("check in only between opening a workshop and viewing the receipt", async () => {
  const { Api, events } = await drawingSession();
  const receipt = vi.spyOn(Api.prototype, "receipt").mockResolvedValue({ state: "done" });
  vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
  await vi.advanceTimersByTimeAsync(90_000);
  expect(receipt).not.toHaveBeenCalled();
  const row = { seq: 1, name: "receipt.ready", time: new Date().toISOString(), data: { status: "complete" } };
  events.mockResolvedValueOnce(new Response(JSON.stringify(row) + "\n").body!);
  button("Make cards").click();
  await vi.advanceTimersByTimeAsync(45_000);
  expect(receipt).toHaveBeenCalledOnce();
  button("Open receipt").click();
  await tick();
  expect(receipt).toHaveBeenCalledTimes(2);
  expect(root.querySelector("[data-screen=receipt]")).toBeTruthy();
  await vi.advanceTimersByTimeAsync(90_000);
  expect(receipt).toHaveBeenCalledTimes(2);
});

test("resume an upload, skip a future event and approve only a valid request", async () => {
  const { send, Api } = await stream(advance(initial, "upload"));
  const approve = vi.spyOn(Api.prototype, "approve").mockResolvedValue({ approved: true });
  await visit();
  await send("workshop.ready", { helpers: ["helper-1"] });
  await send("future.event" as WorkshopEvent["name"]);
  await send("card.queued", queue("c1"));
  const draft = {
    helper: "helper-1", method: "GET", host: "picture.invalid", path: "/p/drawing", binary: "/bin/worker",
  };
  await send("access.requested", { ...draft, request: "short" });
  expect(root.querySelector('[role="group"]')).toBeNull();
  await send("access.requested", { ...draft, request: "draft-helper-1" });
  expect(root.querySelector('[role="group"]')?.getAttribute("aria-label")).toBe("helper-1 wants to fetch your picture");
  expect(document.activeElement).toBe(button("Allow"));
  button("Allow").click();
  await tick();
  expect(approve).toHaveBeenCalledExactlyOnceWith("draft-helper-1");
  expect(root.querySelector('[role="group"]')).toBeNull();
  expect(root.querySelector("[data-card=c1]")).toBeTruthy();
  expect(JSON.parse(sessionStorage.getItem("workshop")!).state.pending).toEqual([]);
});

test("announce a stall once after three failed polls and clear it on a clean empty reply", async () => {
  const { events } = await stream();
  events.mockRejectedValue(new Error("dropped"));
  await visit();
  const status = root.querySelector('[role="status"]');
  await vi.advanceTimersByTimeAsync(500);
  expect(events).toHaveBeenCalledTimes(2);
  expect(root.textContent).not.toContain("Card updates stopped");
  await vi.advanceTimersByTimeAsync(1000);
  expect(events).toHaveBeenCalledTimes(3);
  expect(status?.textContent).toBe("Card updates stopped. Trying again.");
  const message = status!.firstChild;
  await vi.advanceTimersByTimeAsync(2000);
  expect(events).toHaveBeenCalledTimes(4);
  expect(status!.firstChild).toBe(message);
  events.mockResolvedValueOnce(new Response("").body!);
  await vi.advanceTimersByTimeAsync(4000);
  expect(events).toHaveBeenCalledTimes(5);
  expect(status!.textContent).toBe("");
});

test("keep the status line silent through clean empty polls", async () => {
  const { events } = await stream();
  events.mockImplementation(async () => new Response("").body!);
  await visit();
  const status = root.querySelector('[role="status"]');
  for (let i = 0; i < 4; i++) {
    await vi.advanceTimersByTimeAsync(500);
    expect(status?.textContent).toBe("");
  }
  expect(events).toHaveBeenCalledTimes(5);
});

test("restore a failed card without replaying the photo or the peel", async () => {
  const { send } = await stream();
  await visit();
  await send("card.queued", queue("c1"));
  await send("card.made", { card: "c1", helper: "helper-1" });
  expect(root.querySelector(".sticker")).toBeTruthy();
  await send("card.failed", { card: "c1", helper: "helper-1" });
  expect(root.querySelector(".sticker,.peeling")).toBeNull();
  window.dispatchEvent(new Event("pagehide"));
  vi.resetModules();
  const { Api } = await import("../api/client");
  const resume = vi.spyOn(Api.prototype, "events").mockResolvedValue(new ReadableStream());
  await visit();
  expect(resume.mock.calls[0]?.[0]).toBe(3);
  expect(root.querySelector("[data-card=c1]")?.textContent).toContain("Not made");
  expect(root.querySelector(".sticker,.peeling,.rebuild-cover")).toBeNull();
});

test("save the current origin when the workshop advances", async () => {
  const { send } = await stream();
  await visit();
  await send("card.queued", queue("c1"));
  expect(JSON.parse(sessionStorage.getItem("workshop")!).origin).toBe(location.origin);
});

test("offer the hold from grant while waiting for the first card", async () => {
  const { send, Api } = await stream(advance(initial, "upload"));
  vi.spyOn(Api.prototype, "grant").mockResolvedValue({});
  await visit();
  button("Make cards").click();
  await tick();
  expect(root.querySelector('[data-screen=cards]')).toBeTruthy();
  expect.soft(button("Hold to take it back")?.disabled).toBe(false);
  expect.soft(root.querySelector('output[aria-live=polite]')?.textContent).toBe("Making cards...");
  await send("grant.loaded", { request: "draft-helper-1", helper: "helper-1" });
  expect(button("Hold to take it back").disabled).toBe(false);
  await send("card.queued", queue("c1"));
  expect(root.textContent).not.toContain("Making cards...");
  expect(button("Hold to take it back")).toBeTruthy();
});

test("offer only Make cards when the grant failed before the helpers started", async () => {
  const { Api, ApiError, grant, put } = await drawingSession();
  grant.mockRejectedValueOnce(new ApiError(0, "network", ""));
  vi.spyOn(Api.prototype, "receipt").mockResolvedValue({ state: "picture" });
  button("Make cards").click();
  await tick();
  expect(root.querySelector("[role=alert]")?.textContent).toBe("Check your connection");
  expect(root.textContent).not.toContain("Making cards...");
  expect(button("Hold to take it back")).toBeUndefined();
  button("Make cards").click();
  await tick();
  expect(put).toHaveBeenCalledOnce();
  expect(grant).toHaveBeenCalledTimes(2);
  expect(root.textContent).toContain("Making cards...");
  expect(button("Hold to take it back").disabled).toBe(false);
});

test("wait for proof of a start after reloading an upload", async () => {
  const { Api, send } = await stream(advance(initial, "upload"));
  vi.spyOn(Api.prototype, "receipt").mockResolvedValue({ state: "picture" });
  await visit();
  expect(button("Make cards")).toBeTruthy();
  expect(button("Hold to take it back")).toBeUndefined();
  expect(root.textContent).not.toContain("Making cards...");
  await send("workshop.ready", { helpers: ["helper-1"] });
  expect(button("Make cards")).toBeUndefined();
  expect(root.textContent).toContain("Making cards...");
  expect(button("Hold to take it back").disabled).toBe(false);
});

test("clear the grant error on the first event while the receipt is offline", async () => {
  const { Api, send } = await stream(advance(initial, "upload"));
  const { ApiError } = await import("../api/client");
  const offline = new ApiError(0, "network", "");
  vi.spyOn(Api.prototype, "receipt").mockRejectedValue(offline);
  vi.spyOn(Api.prototype, "grant").mockRejectedValue(offline);
  await visit();
  button("Make cards").click();
  await tick();
  const alert = root.querySelector("[role=alert]")!;
  expect(alert.textContent).toBe("Check your connection");
  await send("workshop.ready", { helpers: ["helper-1"] });
  expect(alert.textContent).toBe("");
  expect(button("Hold to take it back").disabled).toBe(false);
});

test.each(["pending", "lost"])("allow take-back when the room is granting and the reply is %s", async reply => {
  const { Api, grant } = await drawingSession();
  if (reply === "pending") grant.mockImplementation(() => new Promise(() => {}));
  else grant.mockRejectedValue(new Error("lost reply"));
  vi.spyOn(Api.prototype, "receipt").mockResolvedValue({ state: "granting" });
  const post = vi.spyOn(Api.prototype, "takeBack").mockResolvedValue({});
  button("Make cards").click();
  await tick();
  expect(grant).toHaveBeenCalledOnce();
  expect(button("Hold to take it back")?.disabled).toBe(false);
  expect(button("Make cards")).toBeUndefined();
  expect(root.querySelector("[role=alert]")?.textContent).toBe("");
  await holdToTakeBack();
  expect(post).toHaveBeenCalledOnce();
  expect(button("Hold to take it back")).toBeUndefined();
});

test("check for a failed start and open the receipt without helpers", async () => {
  const { send, Api } = await stream();
  vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
  const check = vi.spyOn(Api.prototype, "receipt").mockResolvedValue({ state: "failed" });
  const post = vi.spyOn(Api.prototype, "takeBack").mockResolvedValue({});
  await visit();
  await vi.advanceTimersByTimeAsync(45_000);
  expect(check).toHaveBeenCalledOnce();
  expect(root.querySelector("output")?.textContent).toBe("Not finished");
  expect(root.textContent).not.toContain("Making cards...");
  await holdToTakeBack();
  expect(post).toHaveBeenCalledOnce();
  expect(button("Hold to take it back")).toBeUndefined();
  await send("receipt.ready", { status: "no_helpers" });
  check.mockResolvedValue({ state: "failed", takeback: "no_helpers", cards: [],
    N: 0, K: 0, F: 0, pending: 0, unverified: 0 });
  button("Open receipt").click();
  await tick();
  expect(root.querySelector(".card-receipt")?.textContent).toContain("No helper started");
  expect(root.querySelector("li")).toBeNull();
});

test("show a failed room even when queued cards arrive before and after the check", async () => {
  const { Api, send } = await stream();
  vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
  vi.spyOn(Api.prototype, "receipt").mockResolvedValue({ state: "failed" });
  await visit();
  await send("card.queued", queue("c1"));
  const notice = root.querySelector("output")!;
  expect(notice.textContent).toBe("");
  await vi.advanceTimersByTimeAsync(45_000);
  expect.soft(notice.textContent).toBe("Not finished");
  await send("card.queued", queue("c2"));
  expect(notice.textContent).toBe("Not finished");
  expect(button("Hold to take it back").disabled).toBe(false);
});

test("take back the first queued card while the room is still granting", async () => {
  const { send, Api } = await stream();
  const room = vi.spyOn(Api.prototype, "receipt").mockResolvedValue({ state: "granting" });
  const post = vi.spyOn(Api.prototype, "takeBack").mockResolvedValue({});
  await visit();
  expect(button("Hold to take it back").disabled).toBe(false);
  await send("card.queued", queue("c1"));
  const hold = button("Hold to take it back");
  expect(hold.disabled).toBe(false);
  room.mockClear();
  hold.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter" }));
  await vi.advanceTimersByTimeAsync(durations.holdConfirm);
  expect(post).toHaveBeenCalledOnce();
  expect(room).toHaveBeenCalledBefore(post);
  expect(JSON.parse(sessionStorage.getItem("workshop")!).state.screen).toBe("takeback");
});

test("focus the cards heading when the keyboard hold completes", async () => {
  const { send, Api } = await stream();
  vi.spyOn(Api.prototype, "receipt").mockResolvedValue({ state: "ready" });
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

test.each([queue("c1"), { card: "c1", picture: true, helper: "helper-1" }])("show the failure reason as text on the right tile for %o", async data => {
  const { send } = await stream();
  await visit();
  await send("card.queued", queue("c2"));
  await send("card.queued", data);
  await send("card.made", { card: "c1", helper: "helper-1" });
  await send("takeback.committed", { revision: 2 });
  await send("card.not_rebuilt", { replaces: "c1", card: "c3", reason: "render_failed_<b>" });
  const failed = root.querySelector("[data-card=c1]")!;
  expect(failed.textContent).toContain("render failed <b>");
  expect(failed.querySelector("b")).toBeNull();
  expect(root.querySelector("[data-card=c2]")?.textContent).not.toContain("render failed");
  await send("card.rebuilt", { replaces: "c1", card: "c4" });
  expect(root.textContent).not.toContain("render failed");
});

test("leave out a reason that only repeats the stamp", async () => {
  const { send } = await stream();
  await visit();
  await send("card.queued", queue("c1"));
  await send("card.made", { card: "c1", helper: "helper-1" });
  await send("takeback.committed", { revision: 2 });
  await send("card.not_rebuilt", { replaces: "c1", card: "c2", reason: "failed" });
  const card = root.querySelector("[data-card=c1]")!;
  expect(card.textContent).toContain("Not rebuilt yet");
  expect(card.textContent).not.toContain("failed");
  expect(card.querySelector("button")?.textContent).toBe("Try again");
});

test("peel on commit and sweep only the rebuilt tile, never a sent or non-photo card", async () => {
  reduce = false;
  const { send, Api } = await stream();
  vi.spyOn(Api.prototype, "receipt").mockResolvedValue({ state: "ready" });
  const post = vi.spyOn(Api.prototype, "takeBack").mockResolvedValue({});
  await visit();
  for (const card of ["c1", "c2", "c3"]) await send("card.queued", queue(card, card !== "c3"));
  expect(root.querySelector(".sticker")).toBeNull();
  for (const card of ["c1", "c2", "c3"]) await send("card.made", { card, helper: "helper-1" });
  expect(root.querySelectorAll(".sticker")).toHaveLength(2);
  await send("card.released", { card: "c1", recipient: "mock-recipient" });
  expect(root.textContent).toContain("Already sent (demo)");
  const hold = button("Hold to take it back");
  hold.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter" }));
  await vi.advanceTimersByTimeAsync(durations.holdConfirm);
  expect(post).toHaveBeenCalledOnce();
  expect(root.querySelector(".peeling,.rebuild-cover")).toBeNull();
  expect(document.documentElement.hasAttribute("data-cursor-success")).toBe(false);
  await send("takeback.committed", { revision: 2 });
  expect(document.documentElement.hasAttribute("data-cursor-success")).toBe(true);
  expect(root.querySelectorAll(".peeling")).toHaveLength(1);
  expect(root.querySelector("[data-card=c2] .peeling")).toBeTruthy();
  await send("download.cut", { helper: "helper-1" });
  await send("card.rebuilt", { card: "c5", replaces: "c1" });
  expect(root.querySelector(".rebuild-cover")).toBeNull();
  expect(stamp("Rebuilt")).toHaveLength(0);
  await send("card.rebuilt", { card: "c6", replaces: "c2" });
  expect(root.querySelectorAll(".rebuild-cover")).toHaveLength(1);
  expect(root.querySelector("[data-card=c2] .rebuild-cover")).toBeTruthy();
  expect(stamp("Rebuilt")).toHaveLength(1);
  await vi.advanceTimersByTimeAsync(durations.rebuildWave);
  expect(root.querySelector("[data-card=c6] .card-art svg")).toBeTruthy();
  expect(root.querySelector("[data-card=c1] .sticker")).toBeTruthy();
  expect(root.querySelectorAll("li")).toHaveLength(3);
});

test("say which card was stopped, and which were not made", async () => {
  const { send } = await stream();
  await visit();
  for (const card of ["c1", "c2", "c3"]) await send("card.queued", queue(card, true, "helper-2"));
  await send("card.queued", queue("c4", true, "helper-3"));
  await send("card.made", { card: "c1", helper: "helper-2" });
  await send("card.failed", { card: "c2", helper: "helper-2" });
  expect(root.querySelector("[data-card=c2]")?.textContent).toContain("Not made");
  expect(root.querySelector("[data-card=c3]")?.textContent).toContain("Queued");
  await send("takeback.committed", { revision: 2 });
  for (const card of ["c2", "c3", "c4"]) {
    expect(root.querySelector("[data-card=" + card + "]")?.textContent).toContain("Not made");
  }
  await send("download.cut", { helper: "helper-2" });
  expect(stamp("Stopped by OpenShell")).toHaveLength(1);
  const cut = root.querySelector("[data-card=c2]")!;
  expect(cut.textContent).toContain("Stopped by OpenShell");
  expect(cut.textContent).not.toMatch(/Not made|Queued/);
  await send("card.rebuilt", { card: "c5", replaces: "c2" });
  expect(root.querySelector("[data-card=c5]")?.textContent).toContain("Rebuilt");
  expect(root.textContent).not.toContain("Queued");
});

test("resume at the saved cursor without replaying effects or losing a failed tile's retry", async () => {
  reduce = false;
  const { send, events, Api } = await stream();
  const retry = vi.spyOn(Api.prototype, "takeBack").mockResolvedValue({});
  vi.spyOn(Api.prototype, "receipt").mockResolvedValue({ state: "failed", takeback: "incomplete" });
  await visit();
  await send("card.queued", queue("c1"));
  await send("card.made", { card: "c1", helper: "helper-1" });
  window.dispatchEvent(new Event("offline"));
  window.dispatchEvent(new Event("online"));
  await tick();
  expect(events.mock.calls.map(([n]) => n)).toEqual([0, 2]);
  await send("takeback.committed", { revision: 2 });
  await send("card.not_rebuilt", { replaces: "c1", card: "c2", reason: "failed" });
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

test("ignore a late preview after the wall requests a different card", async () => {
  const { createCardWall } = await import("../c/card-wall");
  let finish!: (blob: Blob) => void;
  const current = new Blob(["current"]);
  const load = vi.fn(async (_id: string) => current)
    .mockReturnValueOnce(new Promise<Blob>(resolve => { finish = resolve; }));
  const create = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:current");
  vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
  const wall = createCardWall(root, { load, onRetry: vi.fn() });
  const tile = { ...queue("c1"), id: "c1", photo: false, stamps: [] };
  wall.show([{ ...tile, current: "c2", state: "rebuilt" }]);
  wall.show([{ ...tile, current: "c3", state: "rebuilt" }]);
  await tick();
  expect(load.mock.calls).toEqual([["c2"], ["c3"]]);
  expect(create).toHaveBeenCalledExactlyOnceWith(current);
  finish(new Blob(["old"]));
  await tick();
  expect(create).toHaveBeenCalledOnce();
  wall.destroy();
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
  for (const [card, helper] of [["c1", "helper-1"], ["c2", "helper-2"], ["c3", "helper-3"]] as const) {
    await send("card.queued", queue(card, true, helper));
    await send("card.fetching", { card, helper });
    await send("card.made", { card, helper });
  }
  await send("card.released", { card: "c1", recipient: "mock-recipient" });
  expect(root.querySelectorAll(".card-wall li")).toHaveLength(3);
  expect(stamp("Has your photo")).toHaveLength(3);
  controls();
  await send("takeback.committed", { revision: 2 });
  for (const name of ["download.cut", "fetch.denied", "regrant.refused"] as const) {
    await send(name, { helper: "helper-2" });
  }
  await send("card.rebuilt", { card: "c4", replaces: "c2" });
  await send("card.rebuilt", { card: "c5", replaces: "c3" });
  await send("receipt.ready", { status: "complete" });
  audit.disconnect();
  expect(added).toEqual(["Has your photo", "Has your photo", "Has your photo",
    "Refused", "Rebuilt", "Rebuilt"]);
  expect(stamp("Has your photo")).toHaveLength(1);
  expect(root.querySelectorAll(".sticker")).toHaveLength(1);
  expect(root.querySelector(".rebuild-cover,.landing,.peeling,.postmark-loader")).toBeNull();
  expect(smooth).not.toHaveBeenCalled();
  expect(root.querySelector("output")?.textContent).toContain("2");
  button("Open receipt").click();
  await tick();
  expect(root.querySelector(".card-receipt")?.textContent).toContain("rebuilt 2");
  expect(root.textContent).toContain("already sent (demo) 1");
  // The wall asked for each released card, never for one that held the photo and was not sent.
  expect(card.mock.calls.map(([id]) => id)).toEqual(["c1", "c4", "c5", "c1"]);
  expect(root.querySelectorAll("a[href^='blob:card-']")).toHaveLength(1);
  expect(root.querySelector("a")?.textContent).toBe("Open card 1");
  controls();
  // Three pictures went with the wall, and the link goes with the page.
  expect(revoke).toHaveBeenCalledTimes(3);
  window.dispatchEvent(new Event("pagehide"));
  expect(revoke).toHaveBeenCalledTimes(4);
});

async function drawingSession() {
  vi.stubGlobal("Blob", NodeBlob);
  vi.stubGlobal("crypto", webcrypto);
  const digest = vi.spyOn(webcrypto.subtle, "digest").mockResolvedValue(new ArrayBuffer(32));
  const { Api, ApiError } = await import("../api/client");
  const png = await import("../api/png");
  const picture = new Blob(["drawing"], { type: "image/png" });
  const draw = vi.spyOn(png, "canvasPng").mockResolvedValue(picture);
  vi.spyOn(png, "preparePng").mockImplementation(async blob => blob);
  const open = vi.spyOn(Api.prototype, "open").mockImplementation(async function (this: InstanceType<typeof Api>) {
    return this.workshop = workshop;
  });
  const put = vi.spyOn(Api.prototype, "putPicture").mockResolvedValue({ asset_id: "drawing" });
  const grant = vi.spyOn(Api.prototype, "grant").mockResolvedValue({});
  const events = vi.spyOn(Api.prototype, "events").mockResolvedValue(new ReadableStream());
  vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:drawing");
  await visit();
  return { Api, ApiError, draw, picture, open, put, grant, events, digest };
}

test("busy workshop updates the estimate silently and uploads the original drawing once", async () => {
  const { ApiError, draw, picture, open, put, grant } = await drawingSession();
  open.mockRejectedValueOnce(new ApiError(503, "busy", "Wait about 65 seconds."))
    .mockRejectedValueOnce(new ApiError(503, "busy", "Wait about 55 seconds."));
  button("Make cards").click();
  await vi.advanceTimersByTimeAsync(0);
  expect(root.textContent).toContain("Wait about 65 seconds.");
  const status = root.querySelector('[role=status]')!;
  expect(status.textContent).toBe("Workshop busy. Checking every 10 seconds.");
  const notice = status.firstChild;
  expect(sessionStorage.getItem("workshop")).toBeNull();
  await vi.advanceTimersByTimeAsync(9_999);
  expect(open).toHaveBeenCalledOnce();
  await tick();
  expect(open).toHaveBeenCalledTimes(2);
  expect(root.textContent).toContain("Wait about 55 seconds.");
  expect(root.querySelector('[role=status]')?.firstChild).toBe(notice);
  expect(put).not.toHaveBeenCalled();
  await vi.advanceTimersByTimeAsync(10_000);
  expect(open).toHaveBeenCalledTimes(3);
  expect(draw).toHaveBeenCalledOnce();
  expect(put).toHaveBeenCalledOnce();
  expect(put.mock.calls[0]![0]).toBe(picture);
  expect(grant).toHaveBeenCalledOnce();
  expect(root.querySelector("[data-screen=cards]")).toBeTruthy();
  expect(root.textContent).not.toContain("seconds");
});

test("busy workshop stops checking on pagehide", async () => {
  const { ApiError, open, put } = await drawingSession();
  open.mockRejectedValue(new ApiError(503, "busy", "Wait here."));
  button("Make cards").click();
  await tick();
  expect(root.textContent).toContain("Wait here.");
  expect(root.querySelector('.panel [data-art="helper"]')).not.toBeNull();
  window.dispatchEvent(new Event("pagehide"));
  expect(vi.getTimerCount()).toBe(0);
  await vi.advanceTimersByTimeAsync(30_000);
  expect(open).toHaveBeenCalledOnce();
  expect(put).not.toHaveBeenCalled();
});

test.each([[503, "offline"], [409, "busy"]] as const)(
  "busy workshop returns the canvas after a different error (%s %s)", async (code, reason) => {
    const { ApiError, open, put } = await drawingSession();
    const canvas = root.querySelector("canvas");
    open.mockRejectedValueOnce(new ApiError(503, "busy", "Wait here."))
      .mockRejectedValueOnce(new ApiError(code, reason, "Stop."));
    button("Make cards").click();
    await vi.advanceTimersByTimeAsync(20_000);
    expect(open).toHaveBeenCalledTimes(2);
    expect(root.querySelector("canvas")).toBe(canvas);
    expect(root.querySelector("[role=alert]")?.textContent).toBe("Try again");
    expect(root.textContent).not.toContain("Workshop busy");
    expect(put).not.toHaveBeenCalled();
  },
);

test("a changed drawing lets go of the previous workshop before waiting", async () => {
  const { Api, ApiError, draw, open, put, grant, digest } = await drawingSession();
  put.mockRejectedValueOnce(new ApiError(0, "network", "Try again."));
  button("Make cards").click();
  await tick();
  expect(open).toHaveBeenCalledOnce();
  const changed = new Blob(["changed"], { type: "image/png" });
  draw.mockResolvedValue(changed);
  digest.mockResolvedValue(new Uint8Array(32).fill(1).buffer);
  let released = false;
  open.mockImplementationOnce(async function (this: InstanceType<typeof Api>) {
    released = this.workshop === undefined;
    throw new ApiError(503, "busy", "Wait here.");
  });
  button("Make cards").click();
  await tick();
  expect(open).toHaveBeenCalledTimes(2);
  expect(released).toBe(true);
  expect(put).toHaveBeenCalledOnce();
  await vi.advanceTimersByTimeAsync(10_000);
  expect(put.mock.calls[1]![0]).toBe(changed);
  expect(grant).toHaveBeenCalledOnce();
});

test("retry the same drawing after a lost reply only with proof of upload", async () => {
  const { Api, ApiError, open, put, grant } = await drawingSession();
  const receipt = vi.spyOn(Api.prototype, "receipt").mockResolvedValue({ state: "picture" });
  put.mockRejectedValueOnce(new ApiError(0, "network", "Try again."))
    .mockRejectedValueOnce(new ApiError(409, "wrong_state", "Check the step."));
  button("Make cards").click();
  await tick();
  button("Make cards").click();
  await tick();
  expect(open).toHaveBeenCalledOnce();
  expect(receipt).toHaveBeenCalledOnce();
  expect(grant).toHaveBeenCalledOnce();
});

test("cancel a pending drawing upload before creating the sticker URL", async () => {
  const { put, grant } = await drawingSession();
  let finish!: () => void;
  put.mockReturnValueOnce(new Promise(resolve => {
    finish = () => resolve({ asset_id: "drawing" });
  }));
  button("Make cards").click();
  await tick();
  expect(put).toHaveBeenCalledOnce();
  window.dispatchEvent(new Event("pagehide"));
  finish();
  await tick();
  expect(URL.createObjectURL).not.toHaveBeenCalled();
  expect(grant).not.toHaveBeenCalled();
});

test("upload the canvas, recover from a failed grant and replay the recorded workshop", async () => {
  const { ApiError, picture, put, grant, events } = await drawingSession();
  grant.mockRejectedValueOnce(new ApiError(503, "busy", "Try again"));
  // From android/app/src/test/resources/fixtures/events.ndjson (API export f9e6b2b), with sample request IDs and paths.
  const log = (await import("./scripted.ndjson?raw")).default;
  events.mockResolvedValueOnce(new ReadableStream())
    .mockResolvedValueOnce(new Response(log).body!);
  button("Make cards").click();
  await tick();
  expect(root.querySelector('[role=alert]')?.textContent).toContain("Try again");
  button("Make cards").click();
  await tick();
  expect(put).toHaveBeenCalledExactlyOnceWith(picture);
  expect(grant).toHaveBeenCalledTimes(2);
  const tiles = [...root.querySelectorAll<HTMLElement>(".card-wall li")];
  expect(tiles).toHaveLength(8);
  expect(stamp("Rebuilt")).toHaveLength(5);
  // The envelope and the tag never use the picture, so no helper makes them and nothing is pending.
  expect(tiles.map(tile => tile.querySelector("small")?.textContent)).toEqual([
    "Card 1", "Card 2", "Card 3", "Card 4", "Card 5", "Card 6", "Envelope", "Tag",
  ]);
  expect(tiles.slice(6).map(tile => tile.querySelector<HTMLElement>("[data-art]")?.dataset.art)).toEqual(["envelope", "tag"]);
  for (const tile of tiles.slice(6)) {
    expect(tile.textContent).not.toContain("Queued");
    expect(tile.querySelector(".verdict-stamp,.sticker")).toBeNull();
  }
  expect(root.querySelectorAll('[role="group"]')).toHaveLength(0);
  expect(root.querySelector(".sticker")).toBeTruthy();
  expect(root.querySelector<HTMLElement>(".panel")!.style.getPropertyValue("--sticker-photo"))
    .toBe('url("blob:drawing")');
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

test("keep helper checks when the visitor opens the receipt and reloads it", async () => {
  const { send, Api } = await stream();
  const receipt = { N: 2, K: 2, F: 0, pending: 0, unverified: 0, takeback: "complete" };
  vi.spyOn(Api.prototype, "receipt").mockResolvedValue(receipt);
  await visit();
  for (const card of ["c1", "c2"]) {
    await send("card.queued", queue(card));
    await send("card.made", { card, helper: "helper-1" });
  }
  await send("takeback.committed");
  for (const helper of ["helper-1", "helper-2", "helper-3"]) {
    await send("download.none_open", { helper });
    await send("fetch.denied", { helper });
    await send("regrant.refused", { helper });
  }
  await send("card.rebuilt", { replaces: "c1", card: "c3" });
  await send("card.rebuilt", { replaces: "c2", card: "c4" });
  await send("receipt.ready", { status: "complete" });
  expect(stamp("Rebuilt")).toHaveLength(2);
  expect(root.querySelector(".card-wall")?.textContent).not.toMatch(/Nothing open|Blocked|Refused/);
  button("Open receipt").click();
  await tick();
  const counts = () => [...root.querySelectorAll(".receipt-checks [role=img]")].map(el => el.getAttribute("aria-label"));
  const expected = ["Nothing open, 3 helpers", "Blocked, 3 helpers", "Refused, 3 helpers"];
  expect.soft(counts()).toEqual(expected);
  window.dispatchEvent(new Event("pagehide"));
  vi.resetModules();
  const next = await import("../api/client");
  vi.spyOn(next.Api.prototype, "receipt").mockResolvedValue(receipt);
  await visit();
  expect(counts()).toEqual(expected);
});

test("show receipt links in card order while other downloads hang or fail", async () => {
  const tiles = ["c1", "c2", "c3", "c4"].map(id => ({ id, released: true, picture: true, stamps: [] }));
  const { Api } = await stream({ ...cards, tiles, ready: true, screen: "receipt" });
  vi.spyOn(Api.prototype, "receipt").mockResolvedValue({ state: "done" });
  let first!: (blob: Blob) => void;
  let third!: (blob: Blob) => void;
  vi.spyOn(Api.prototype, "card")
    .mockImplementationOnce(() => new Promise(resolve => { first = resolve; }))
    .mockRejectedValueOnce(new Error("unavailable"))
    .mockImplementationOnce(() => new Promise(resolve => { third = resolve; }))
    .mockResolvedValueOnce(new Blob());
  const create = vi.spyOn(URL, "createObjectURL").mockReturnValueOnce("blob:last").mockReturnValue("blob:third");
  const revoke = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
  const links = () => [...root.querySelectorAll("a")].map(a => [a.textContent, a.href]);
  await visit();
  expect(links()).toEqual([["Open card 4", "blob:last"]]);
  expect([...root.querySelectorAll("[role=alert]")].at(-1)!.textContent).toBe("Try again");
  expect([...root.querySelectorAll("button")].filter(b => b.textContent === "Open receipt")).toHaveLength(1);
  third(new Blob());
  await tick();
  expect(links()).toEqual([["Open card 3", "blob:third"], ["Open card 4", "blob:last"]]);
  window.dispatchEvent(new Event("pagehide"));
  first(new Blob());
  await tick();
  expect(create).toHaveBeenCalledTimes(2);
  expect(revoke).toHaveBeenCalledWith("blob:last");
  expect(revoke).toHaveBeenCalledWith("blob:third");
});

test("two failed card downloads leave one way to open the receipt again", async () => {
  const tiles = ["c1", "c2"].map(id => ({ id, released: true, picture: true, stamps: [] }));
  const { Api } = await stream({ ...cards, tiles, ready: true, screen: "receipt" });
  vi.spyOn(Api.prototype, "receipt").mockResolvedValue({ state: "done" });
  const card = vi.spyOn(Api.prototype, "card").mockRejectedValue(new Error("unavailable"));
  await visit();
  const again = () => [...root.querySelectorAll("button")].filter(b => b.textContent === "Open receipt");
  expect(again()).toHaveLength(1);
  card.mockResolvedValue(new Blob());
  again()[0]!.click();
  await tick();
  expect(root.querySelectorAll("a")).toHaveLength(2);
  expect(again()).toHaveLength(0);
  expect([...root.querySelectorAll("[role=alert]")].at(-1)!.textContent).toBe("");
});

test("restore the full ledger without opening a new stream", async () => {
  const { Api, events } = await stream({ ...cards, ready: true, screen: "receipt" });
  vi.spyOn(Api.prototype, "receipt").mockResolvedValue({
    N: 1, K: 1, F: 0, pending: 0, unverified: 0, S: 0, takeback: "complete",
  });
  await visit();
  expect(root.querySelector(".card-receipt h2")?.textContent).toBe("Taken back");
  expect(root.querySelectorAll("dd")).toHaveLength(4);
  expect(root.querySelector(".receipt-checks")).toBeNull();
  expect(events).not.toHaveBeenCalled();
});

test("respect the picture flag and replacement ID even without a template", async () => {
  reduce = false;
  const { send } = await stream();
  await visit();
  for (const card of ["c1", "c2", "c3"]) {
    await send("card.queued", { card, helper: "helper-1", picture: card !== "c3" });
    await send("card.made", { card, helper: "helper-1" });
  }
  await send("card.released", { card: "c1", recipient: "mock-recipient" });
  expect(stamp("Has your photo")).toHaveLength(2);
  expect(root.querySelector("[data-card=c3] .sticker")).toBeNull();
  await send("takeback.committed", { revision: 2 });
  expect(root.querySelectorAll(".peeling")).toHaveLength(1);
  await send("card.rebuilt", { card: "c4", replaces: "c2" });
  expect(root.querySelector("[data-card=c2] .rebuild-cover")).toBeTruthy();
  await send("card.rebuilt", { card: "c5", replaces: "c1" });
  expect(root.querySelector("[data-card=c1] .rebuild-cover")).toBeNull();
  expect(root.querySelectorAll("li")).toHaveLength(3);
  expect(stamp("Rebuilt")).toHaveLength(1);
});

async function holdToTakeBack() {
  button("Hold to take it back").dispatchEvent(new KeyboardEvent("keydown", { key: "Enter" }));
  await vi.advanceTimersByTimeAsync(durations.holdConfirm);
}

async function unfinished(withReceipt = true) {
  const tools = await stream();
  const receipt = vi.spyOn(tools.Api.prototype, "receipt").mockResolvedValue({
    state: "failed", takeback: "incomplete", N: 1, K: 0, F: 1, pending: 0, unverified: 0,
  });
  await visit();
  await tools.send("card.queued", queue("c1"));
  await tools.send("takeback.committed", { revision: 2 });
  await tools.send("card.not_rebuilt", { card: "c2", replaces: "c1", reason: "failed" });
  if (withReceipt) await tools.send("receipt.ready", { status: "incomplete" });
  return { ...tools, receipt };
}

test.each(["late", "missing"])("retry a failed rebuild with a %s receipt event", async mode => {
  const { Api, send } = await unfinished(false);
  const post = vi.spyOn(Api.prototype, "takeBack").mockResolvedValue({});
  button("Try again").click();
  await tick();
  expect(post).not.toHaveBeenCalled();
  if (mode === "late") await send("receipt.ready", { status: "incomplete" });
  else await vi.advanceTimersByTimeAsync(4000);
  expect(post).toHaveBeenCalledOnce();
  expect(button("Open receipt")).toBeUndefined();
  await send("card.rebuilt", { card: "c3", replaces: "c1" });
  await send("receipt.ready", { status: "complete" });
  expect(stamp("Not rebuilt yet")).toHaveLength(0);
  expect(stamp("Rebuilt")).toHaveLength(1);
  expect(button("Open receipt")).toBeTruthy();
});

test("a retry that is still checking cannot displace an opened receipt", async () => {
  const { receipt, Api } = await unfinished();
  const post = vi.spyOn(Api.prototype, "takeBack").mockResolvedValue({});
  let answer!: () => void;
  receipt.mockImplementationOnce(() => new Promise(resolve => { answer = () => resolve({ state: "failed" }); }));
  button("Try again").click();
  await tick();
  button("Open receipt").click();
  await tick();
  expect(root.querySelector(".card-receipt")).toBeTruthy();
  answer();
  await tick();
  expect(post).not.toHaveBeenCalled();
  expect(root.querySelector(".card-receipt")).toBeTruthy();
  expect(root.querySelector(".card-wall")).toBeNull();
});

test("show the steps of a retry while its request still runs", async () => {
  const { send, Api } = await unfinished();
  let finish!: () => void;
  vi.spyOn(Api.prototype, "takeBack").mockImplementation(() =>
    new Promise(resolve => { finish = () => resolve({}); }));
  button("Try again").click();
  await tick();
  // The old receipt is out of date now.
  expect(button("Open receipt")).toBeUndefined();
  await send("regrant.refused", { helper: "helper-1" });
  expect(stamp("Refused")).toHaveLength(0);
  expect(stamp("Not rebuilt yet")).toHaveLength(1);
  await send("card.rebuilt", { card: "c3", replaces: "c1" });
  await send("receipt.ready", { status: "complete" });
  expect(button("Open receipt")).toBeTruthy();
  finish();
  await tick();
  expect(button("Open receipt")).toBeTruthy();
  expect(root.querySelector("[role=alert]")?.textContent).toBe("");
});

test.each(["empty stream", "empty response"])("keep the earlier receipt when a retry changed nothing (%s)", async kind => {
  const { Api, events } = await unfinished();
  const { ApiError } = await import("../api/client");
  events.mockResolvedValueOnce(new Response("").body!).mockRejectedValueOnce(new Error("offline"));
  if (kind === "empty stream") events.mockResolvedValueOnce(new Response("").body!);
  else events.mockRejectedValueOnce(new ApiError(200, "response", ""));
  vi.spyOn(Api.prototype, "takeBack").mockRejectedValue(new ApiError(500, "server", "Server detail"));
  button("Try again").click();
  await vi.advanceTimersByTimeAsync(500);
  expect(button("Open receipt")).toBeUndefined();
  await vi.advanceTimersByTimeAsync(500);
  expect(root.querySelector("[role=alert]")?.textContent).toBe("Try again");
  button("Open receipt").click();
  await tick();
  expect(root.querySelector(".card-receipt")).toBeTruthy();
});

test.each(["pending", "offline"])("restore a failed retry while events are %s", async mode => {
  const { Api, events } = await unfinished();
  const { ApiError } = await import("../api/client");
  const post = vi.spyOn(Api.prototype, "takeBack").mockRejectedValue(new ApiError(0, "network", ""));
  if (mode === "offline") events.mockRejectedValue(new Error("offline"));
  button("Try again").click();
  await tick();
  expect.soft(root.querySelector("[role=alert]")?.textContent).toBe("Check your connection");
  expect(button("Open receipt")).toBeUndefined();
  await vi.advanceTimersByTimeAsync(4000);
  expect.soft(button("Open receipt")).toBeTruthy();
  button("Try again").click();
  await tick();
  expect(post).toHaveBeenCalledTimes(2);
});

test("let queued retry events replace the earlier result before offering it again", async () => {
  const { Api, send } = await unfinished();
  vi.spyOn(Api.prototype, "takeBack").mockRejectedValue(new Error("lost reply"));
  button("Try again").click();
  await vi.advanceTimersByTimeAsync(500);
  expect(button("Open receipt")).toBeUndefined();
  await send("card.rebuilt", { replaces: "c1", card: "c3" });
  await send("receipt.ready", { status: "complete" });
  expect(root.querySelector("[role=alert]")?.textContent).toBe("");
  expect(stamp("Rebuilt")).toHaveLength(1);
  expect(button("Open receipt")).toBeTruthy();
});

test("offer another try when a take-back stops after the withdrawal", async () => {
  const { send, Api } = await stream();
  const { ApiError } = await import("../api/client");
  let drop!: () => void;
  const post = vi.spyOn(Api.prototype, "takeBack").mockImplementationOnce(() =>
    new Promise((_, reject) => { drop = () => reject(new ApiError(503, "busy", "Server detail")); }));
  const receipt = vi.spyOn(Api.prototype, "receipt").mockResolvedValueOnce({ state: "ready" })
    .mockResolvedValue({ state: "taking_back" });
  await visit();
  await send("card.queued", queue("c1"));
  await send("card.made", { card: "c1", helper: "helper-1" });
  await holdToTakeBack();
  await send("takeback.committed", { revision: 2 });
  drop();
  await tick();
  // The request ended, the take-back did not.
  expect(button("Try again")).toBeUndefined();
  expect(root.querySelector("[role=alert]")?.textContent).toBe("");
  await send("download.none_open", { helper: "helper-1" });
  receipt.mockResolvedValue({ state: "failed" });
  await vi.advanceTimersByTimeAsync(2000);
  expect(root.querySelector("[role=alert]")?.textContent).toBe("Not finished");
  controls();
  post.mockResolvedValue({});
  button("Try again").click();
  await tick();
  expect(post).toHaveBeenCalledTimes(2);
  expect(button("Try again")).toBeUndefined();
  expect(root.querySelector("[role=alert]")?.textContent).toBe("");
  await send("card.rebuilt", { card: "c2", replaces: "c1" });
  await send("receipt.ready", { status: "complete" });
  expect(button("Open receipt")).toBeTruthy();
});

test("a result that arrives late replaces the offer of another try", async () => {
  const { send, Api } = await stream({ ...cards, after: 1, screen: "takeback", committed: true,
    tiles: [{ id: "c1", helper: "helper-1", picture: true, released: false, stamps: ["Has your photo"] }] });
  vi.spyOn(Api.prototype, "receipt").mockResolvedValue({ state: "failed" });
  await visit();
  await tick();
  expect(button("Try again")).toBeTruthy();
  await send("receipt.ready", { status: "incomplete" });
  expect(button("Try again")).toBeUndefined();
  expect(button("Open receipt")).toBeTruthy();
  expect(root.querySelector("[role=alert]")?.textContent).toBe("");
});

test("stop checking a take-back when the session is gone", async () => {
  const { Api } = await stream({ ...cards, after: 1, screen: "takeback", committed: true,
    tiles: [{ id: "c1", helper: "helper-1", picture: true, released: false, stamps: ["Has your photo"] }] });
  const { ApiError } = await import("../api/client");
  const receipt = vi.spyOn(Api.prototype, "receipt").mockRejectedValue(new ApiError(401, "session", "Server detail"));
  await visit();
  await tick();
  expect(root.querySelector("[role=alert]")?.textContent).toBe("Session expired");
  expect(button("Start over")).toBeTruthy();
  const checks = receipt.mock.calls.length;
  await vi.advanceTimersByTimeAsync(10_000);
  expect(receipt).toHaveBeenCalledTimes(checks);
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

test("offer a working retry after commit even if the hold reply never arrives", async () => {
  const { Api, send } = await stream();
  const post = vi.spyOn(Api.prototype, "takeBack").mockReturnValue(new Promise(() => {}));
  const room = vi.spyOn(Api.prototype, "receipt").mockResolvedValue({ state: "granting" });
  await visit();
  await holdToTakeBack();
  room.mockResolvedValue({ state: "taking_back" });
  await send("takeback.committed");
  expect(button("Try again")).toBeUndefined();
  room.mockResolvedValue({ state: "failed" });
  await vi.advanceTimersByTimeAsync(2000);
  expect(root.querySelector("[role=alert]")?.textContent).toBe("Not finished");
  button("Try again").click();
  await tick();
  expect(post).toHaveBeenCalledTimes(2);
});

test.each(["wall", "receipt"])("let the %s retry after receipt.ready while the hold reply hangs", async source => {
  const { Api, send } = await stream();
  vi.spyOn(Api.prototype, "receipt").mockResolvedValue({
    state: "failed", takeback: "incomplete", N: 1, K: 0, F: 1, pending: 0, unverified: 0,
  });
  let finish!: () => void;
  const post = vi.spyOn(Api.prototype, "takeBack").mockImplementationOnce(() =>
    new Promise(resolve => { finish = () => resolve({}); })).mockReturnValue(new Promise(() => {}));
  await visit();
  await send("card.queued", queue("c1"));
  await holdToTakeBack();
  await send("takeback.committed");
  await send("card.not_rebuilt", { card: "c2", replaces: "c1" });
  await send("receipt.ready", { status: "incomplete" });
  if (source === "receipt") {
    button("Open receipt").click();
    await tick();
  }
  button("Try again").click();
  await tick();
  expect(post).toHaveBeenCalledTimes(2);
  finish();
  await tick();
  // The old reply must not release the new request.
  button("Try again").click();
  await tick();
  expect(post).toHaveBeenCalledTimes(2);
  await send("receipt.ready", { status: "incomplete" });
  button("Try again").click();
  await tick();
  expect(post).toHaveBeenCalledTimes(3);
});

test.each(["taking_back", "done"])("skip a second hold after a lost reply when the room is %s", async state => {
  const { Api } = await stream();
  const room = vi.spyOn(Api.prototype, "receipt").mockResolvedValueOnce({ state: "ready" })
    .mockResolvedValue({ state });
  const post = vi.spyOn(Api.prototype, "takeBack").mockRejectedValue(new Error("lost reply"));
  await visit();
  window.dispatchEvent(new Event("offline"));
  await holdToTakeBack();
  expect(post).toHaveBeenCalledOnce();
  button("Hold to take it back").dispatchEvent(new KeyboardEvent("keyup", { key: "Enter" }));
  await holdToTakeBack();
  expect(post).toHaveBeenCalledOnce();
  expect(room).toHaveBeenCalledTimes(2);
});

test("check a late commit after the hold request failed", async () => {
  const { Api, send } = await stream();
  vi.spyOn(Api.prototype, "takeBack").mockRejectedValue(new Error("lost reply"));
  const check = vi.spyOn(Api.prototype, "receipt").mockResolvedValueOnce({ state: "granting" })
    .mockResolvedValueOnce({ state: "taking_back" })
    .mockResolvedValue({ state: "failed" });
  await visit();
  await send("card.queued", queue("c1"));
  await holdToTakeBack();
  expect(button("Hold to take it back").disabled).toBe(false);
  expect(check).toHaveBeenCalledOnce();
  await send("takeback.committed");
  expect(check).toHaveBeenCalledTimes(2);
  expect(root.querySelector("[role=alert]")?.textContent).toBe("");
  expect(button("Try again")).toBeUndefined();
  await vi.advanceTimersByTimeAsync(2000);
  expect(button("Try again")).toBeTruthy();
  expect(root.querySelector("[role=alert]")?.textContent).toBe("Not finished");
});

test.each(["download.not_cut", "regrant.allowed", "fetch.not_denied",
  "fetch.could_not_check", "regrant.could_not_check"] as const)("resume after saving %s", async name => {
  const { send } = await stream();
  await visit();
  await send("card.queued", queue("c1"));
  await send("takeback.committed");
  await send(name, { helper: "helper-1" });
  const saved = JSON.parse(sessionStorage.getItem("workshop")!).state;
  expect(saved.tiles[0].stamps).toHaveLength(1);
  window.dispatchEvent(new Event("pagehide"));
  vi.resetModules();
  const { Api } = await import("../api/client");
  const events = vi.spyOn(Api.prototype, "events").mockResolvedValue(new ReadableStream());
  await visit();
  expect(events.mock.calls[0]?.[0]).toBe(saved.after);
  expect(root.querySelector("[data-card=c1]")).toBeTruthy();
});

test("limit an unattributed stop to the unfinished cards of that helper", async () => {
  const { send } = await stream();
  await visit();
  await send("card.queued", queue("c1"));
  await send("card.queued", queue("c2"));
  await send("card.queued", queue("c3", true, "helper-2"));
  await send("card.queued", { card: "c4", picture: true, helper: "helper-1" });
  for (const card of ["c1", "c4"]) await send("card.made", { card, helper: "helper-1" });
  await send("takeback.committed");
  await send("download.cut", { helper: "helper-1" });
  expect(root.querySelector("[data-card=c2]")?.textContent).toContain("Stopped by OpenShell");
  expect(stamp("Stopped by OpenShell")).toHaveLength(1);
  await send("card.rebuilt", { replaces: "c2", card: "c5" });
  expect(root.querySelector("[data-card=c5]")?.textContent).toContain("Stopped by OpenShell");
  expect(stamp("Stopped by OpenShell")).toHaveLength(1);
});

test("keep warnings on waiting cards and on replacements without a template", async () => {
  const { send } = await stream();
  await visit();
  const helper = "helper-1";
  await send("card.queued", queue("c1"));
  await send("card.queued", { card: "c2", helper, picture: true });
  await send("card.made", { card: "c2", helper });
  await send("takeback.committed");
  await send("fetch.could_not_check", { helper });
  expect(root.querySelector("[data-card=c1]")?.textContent).toContain("Not checked");
  await send("regrant.refused", { helper });
  await send("card.not_rebuilt", { card: "c3", replaces: "c2" });
  const card = root.querySelector("[data-card=c2]")!;
  expect(card.textContent).toContain("Not checked");
  expect(card.textContent).toContain("Not rebuilt yet");
  expect(card.textContent).not.toContain("Refused");
});

test.each(["complete", "already_taken_back"])("keep the failure stamp without retry after %s", async status => {
  const { send } = await stream();
  await visit();
  await send("card.queued", queue("c1"));
  await send("takeback.committed");
  await send("card.not_rebuilt", { card: "c2", replaces: "c1", reason: "render_failed" });
  expect(button("Try again")).toBeTruthy();
  await send("receipt.ready", { status });
  expect(stamp("Not rebuilt yet")).toHaveLength(1);
  expect(root.textContent).toContain("render failed");
  expect(button("Open receipt")).toBeTruthy();
  expect(button("Try again")).toBeUndefined();
});

test("keep late retry events after a lost reply and a stopped room", async () => {
  const { Api, send } = await unfinished();
  vi.spyOn(Api.prototype, "takeBack").mockRejectedValue(new Error("lost reply"));
  button("Try again").click();
  await vi.advanceTimersByTimeAsync(5000);
  expect(button("Open receipt")).toBeTruthy();
  await send("regrant.refused", { helper: "helper-1" });
  expect(button("Open receipt")).toBeUndefined();
  expect(stamp("Refused")).toHaveLength(0);
  expect(stamp("Not rebuilt yet")).toHaveLength(1);
  await send("card.rebuilt", { replaces: "c1", card: "c3" });
  await send("receipt.ready", { status: "complete" });
  expect(stamp("Rebuilt")).toHaveLength(1);
  expect(button("Open receipt")).toBeTruthy();
  expect(root.querySelector("[role=alert]")?.textContent).toBe("");
  expect(JSON.parse(sessionStorage.getItem("workshop")!).state.status).toBe("complete");
});
