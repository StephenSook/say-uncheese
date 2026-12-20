import { expect, test, vi } from "vitest";
import { Api, ApiError } from "../api/client";
import { mount } from "./app";
import { advance, initial } from "./flow";

test("show stalled updates and clear the notice when the stream resumes", async () => {
  vi.useFakeTimers();
  const workshop = { workshop_id: "w".repeat(16), token: crypto.randomUUID() };
  const state = advance(advance(initial, "upload"), "grant");
  sessionStorage.setItem("workshop", JSON.stringify({ workshop, state }));
  const root = document.createElement("main");
  const message = "Card updates stopped. Trying again.";
  let attempts = 0;
  vi.spyOn(Api.prototype, "events").mockImplementation(async () => {
    if (++attempts <= 3) throw new Error("offline");
    const row = { seq: 1, name: "receipt.ready", time: new Date().toISOString(), data: {} };
    return new Response(JSON.stringify(row) + "\n").body!;
  });
  const close = mount(root);
  try {
    await vi.advanceTimersByTimeAsync(1500);
    expect(root.textContent).toContain(message);
    await vi.advanceTimersByTimeAsync(2000);
    expect(root.textContent).toContain("Open receipt");
    expect(root.textContent).not.toContain(message);
  } finally {
    close();
    sessionStorage.clear();
    vi.useRealTimers();
    vi.restoreAllMocks();
  }
});

test("restore the wall and cursor together and link only released cards with local URLs", async () => {
  const workshop = { workshop_id: "w".repeat(16), token: crypto.randomUUID() };
  const state = advance(advance(initial, "upload"), "grant");
  sessionStorage.setItem("workshop", JSON.stringify({ workshop, state }));
  const root = document.createElement("main");
  const cursor: number[] = [];
  const events = vi.spyOn(Api.prototype, "events").mockImplementation(async (after) => {
    cursor.push(after);
    return new ReadableStream({ start(c) {
      const rows = after ? [
        ["regrant.refused", { helper: "helper-2" }], ["card.rebuilt", { card: "c3", replaces: "c2" }],
        ["receipt.ready", { status: "incomplete" }],
      ] : [
        ["future.event", {}],
        ["card.made", { card: "c1", helper: "helper-1" }],
        ["card.released", { card: "c1", recipient: "mock-recipient" }],
        ["card.made", { card: "c2", helper: "helper-2" }],
        ["download.cut", { helper: "helper-2" }],
        ["takeback.committed", { revision: 1 }],
      ];
      rows.forEach(([name, data], i) => {
        const event = { seq: after + i + 1, name, time: new Date().toISOString(), data };
        c.enqueue(new TextEncoder().encode(JSON.stringify(event) + "\n"));
      });
    } });
  });
  vi.spyOn(Api.prototype, "receipt").mockResolvedValue({ N: 1, K: 1, F: 0, pending: 0, unverified: 0, D: 0 });
  vi.spyOn(Api.prototype, "card").mockResolvedValue(new Blob());
  const url = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:card");
  const stop = mount(root);
  await vi.waitFor(() => expect(root.textContent).toContain("Has your photo"));
  stop();
  const close = mount(root);
  await vi.waitFor(() => expect(root.textContent).toContain("Open receipt"));
  expect(root.querySelectorAll("li")).toHaveLength(2);
  expect(root.textContent).toContain("Rebuilt");
  expect(events).toHaveBeenCalledTimes(2);
  expect(cursor).toEqual([0, 6]);
  expect(root.textContent).toContain("Refused");
  expect(root.textContent).not.toContain("Stopped by OpenShell");
  root.querySelector("button")!.click();
  await vi.waitFor(() => expect(root.querySelector("a")?.href).toBe("blob:card"));
  expect(root.textContent).toMatch(/rebuilt.*1/i);
  expect(root.textContent).toContain("Take-back incomplete");
  expect(url).toHaveBeenCalledOnce();
  close();
  sessionStorage.clear();
  vi.restoreAllMocks();
});

test("recover offline take-back without allowing a late POST to close the receipt", async () => {
  const workshop = { workshop_id: "w".repeat(16), token: crypto.randomUUID() };
  const state = advance(advance(initial, "upload"), "grant");
  sessionStorage.setItem("workshop", JSON.stringify({ workshop, state }));
  const root = document.createElement("main");
  let finish!: () => void;
  const pending = new Promise<{}>(resolve => { finish = () => resolve({}); });
  vi.spyOn(Api.prototype, "takeBack").mockReturnValue(pending);
  vi.spyOn(Api.prototype, "receipt").mockResolvedValueOnce({ state: "ready" })
    .mockResolvedValue({ state: "done", N: 1, K: 1, F: 0, pending: 0, unverified: 0, D: 0 });
  const events = vi.spyOn(Api.prototype, "events").mockImplementation(async (after) =>
    new ReadableStream({ start(c) {
      const rows = after ? [
        ["card.rebuilt", { card: "c2", replaces: "c1" }], ["receipt.ready", { status: "complete" }],
      ] : [
        ["card.made", { card: "c1", helper: "helper-1" }], ["takeback.committed", { revision: 1 }],
      ];
      rows.forEach(([name, data], i) => {
        const row = { seq: after + i + 1, name, time: new Date().toISOString(), data };
        c.enqueue(new TextEncoder().encode(JSON.stringify(row) + "\n"));
      });
    } }));
  vi.useFakeTimers();
  const close = mount(root);
  root.querySelector("button")!.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter" }));
  vi.advanceTimersByTime(600);
  await vi.advanceTimersByTimeAsync(1);
  expect(Api.prototype.takeBack).toHaveBeenCalledOnce();
  window.dispatchEvent(new Event("offline"));
  expect(root.textContent).not.toContain("Rebuilt");
  window.dispatchEvent(new Event("online"));
  await vi.advanceTimersByTimeAsync(1);
  expect(events.mock.calls.map(([seq]) => seq)).toEqual([0, 2]);
  expect(root.querySelectorAll('[data-stamp="Rebuilt"]')).toHaveLength(1);
  root.querySelector("button")!.click();
  finish();
  await vi.advanceTimersByTimeAsync(1);
  expect(root.textContent).toContain("Receipt");
  close();
  sessionStorage.clear();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

test.each([
  ["the request fails", undefined], ["the page reloads", "takeback"],
] as const)("offer another try when a take-back stops early and %s", async (_, screen) => {
  const workshop = { workshop_id: "w".repeat(16), token: crypto.randomUUID() };
  const tiles = advance(advance(initial, "upload"), "grant");
  sessionStorage.setItem("workshop", JSON.stringify({ workshop, state: { ...tiles, screen: screen ?? "cards" } }));
  const root = document.createElement("main");
  let drop!: (error: Error) => void;
  const late = new Promise<never>((_, reject) => { drop = reject; });
  const takeBack = vi.spyOn(Api.prototype, "takeBack").mockResolvedValue({});
  if (!screen) takeBack.mockReturnValueOnce(late);
  const receipt = vi.spyOn(Api.prototype, "receipt").mockResolvedValue({ state: "ready" });
  let log!: ReadableStreamDefaultController<Uint8Array>;
  vi.spyOn(Api.prototype, "events").mockImplementation(async () => new ReadableStream({ start(c) { log = c; } }));
  let seq = 0;
  const send = (name: string, data: object) => log.enqueue(new TextEncoder().encode(
    JSON.stringify({ seq: ++seq, name, time: new Date().toISOString(), data }) + "\n"));
  const again = () => [...root.querySelectorAll("button")].find(b => b.textContent === "Try again");
  vi.useFakeTimers();
  const close = mount(root);
  try {
    if (!screen) {
      root.querySelector("button")!.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter" }));
      await vi.advanceTimersByTimeAsync(601);
      // The helpers may still be busy with the first try.
      receipt.mockResolvedValueOnce({ state: "taking_back" });
      send("takeback.committed", { revision: 1 });
      await vi.advanceTimersByTimeAsync(1);
      drop(new TypeError("offline"));
      await vi.advanceTimersByTimeAsync(1);
      expect(again()).toBeUndefined();
      await vi.advanceTimersByTimeAsync(2000);
    } else await vi.advanceTimersByTimeAsync(1);
    again()!.click();
    await vi.advanceTimersByTimeAsync(1);
    expect(takeBack).toHaveBeenCalledTimes(screen ? 1 : 2);
    expect(again()).toBeUndefined();
    send("receipt.ready", { status: "complete" });
    await vi.advanceTimersByTimeAsync(1);
    expect(root.textContent).toContain("Open receipt");
    expect(root.querySelector('[role="alert"]')!.textContent).toBe("");
  } finally {
    close();
    sessionStorage.clear();
    vi.useRealTimers();
    vi.restoreAllMocks();
  }
});

test("check in only while a visitor can see the cards", async () => {
  vi.useFakeTimers();
  const workshop = { workshop_id: "w".repeat(16), token: crypto.randomUUID() };
  const state = advance(advance(initial, "upload"), "grant");
  sessionStorage.setItem("workshop", JSON.stringify({ workshop, state }));
  vi.spyOn(Api.prototype, "events").mockImplementation(() => new Promise(() => {}));
  const receipt = vi.spyOn(Api.prototype, "receipt").mockRejectedValue(new Error("offline"));
  const visible = vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
  const root = document.createElement("main");
  const close = mount(root);
  try {
    await vi.advanceTimersByTimeAsync(90_000);
    expect(receipt).toHaveBeenCalledTimes(2);
    expect(root.querySelector('[role="alert"]')?.textContent).toBe("");
    visible.mockReturnValue("hidden");
    await vi.advanceTimersByTimeAsync(900_000);
    expect(receipt).toHaveBeenCalledTimes(2);
    visible.mockReturnValue("visible");
    await vi.advanceTimersByTimeAsync(45_000);
    expect(receipt).toHaveBeenCalledTimes(3);
    close();
    await vi.advanceTimersByTimeAsync(900_000);
    expect(receipt).toHaveBeenCalledTimes(3);
  } finally {
    close();
    sessionStorage.clear();
    vi.useRealTimers();
    vi.restoreAllMocks();
  }
});

test("let the next visitor have the workshop while a receipt is open", async () => {
  vi.useFakeTimers();
  const workshop = { workshop_id: "w".repeat(16), token: crypto.randomUUID() };
  sessionStorage.setItem("workshop", JSON.stringify({ workshop, state: { ...initial, screen: "receipt" } }));
  const receipt = vi.spyOn(Api.prototype, "receipt").mockResolvedValue({ state: "done" });
  const root = document.createElement("main");
  const close = mount(root);
  try {
    await vi.advanceTimersByTimeAsync(1);
    expect(root.textContent).toContain("Receipt");
    const loaded = receipt.mock.calls.length;
    expect(loaded).toBeGreaterThan(0);
    await vi.advanceTimersByTimeAsync(900_000);
    expect(receipt).toHaveBeenCalledTimes(loaded);
  } finally {
    close();
    sessionStorage.clear();
    vi.useRealTimers();
    vi.restoreAllMocks();
  }
});

test("do not check in before a drawing is sent", async () => {
  vi.useFakeTimers();
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(
    { fillRect: vi.fn() } as unknown as CanvasRenderingContext2D);
  const receipt = vi.spyOn(Api.prototype, "receipt").mockRejectedValue(new Error("offline"));
  const close = mount(document.createElement("main"));
  await vi.advanceTimersByTimeAsync(90_000);
  expect(receipt).not.toHaveBeenCalled();
  close();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

/** Mount a saved visit with a stream that the test feeds. */
function visit(screen: "cards" | "takeback" | "receipt") {
  vi.useFakeTimers();
  const workshop = { workshop_id: "w".repeat(16), token: crypto.randomUUID() };
  const ready = screen === "receipt";
  const state = { ...advance(advance(initial, "upload"), "grant"), screen, ready, committed: screen !== "cards",
    status: ready ? "incomplete" : undefined };
  sessionStorage.setItem("workshop", JSON.stringify({ workshop, state }));
  let log: ReadableStreamDefaultController<Uint8Array> | undefined;
  const events = vi.spyOn(Api.prototype, "events").mockImplementation(async () =>
    new ReadableStream({ start(c) { log = c; } }));
  let seq = 0;
  const root = document.createElement("main");
  const find = (text: string) => [...root.querySelectorAll("button")].find(b => b.textContent === text);
  return {
    root, events, find, close: mount(root),
    send: (name: string, data: object) => log!.enqueue(new TextEncoder().encode(
      JSON.stringify({ seq: ++seq, name, time: new Date().toISOString(), data }) + "\n")),
    async hold() {
      root.querySelector("button")!.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter" }));
      await vi.advanceTimersByTimeAsync(601);
    },
  };
}

function leave(close: () => void) {
  close();
  sessionStorage.clear();
  vi.useRealTimers();
  vi.restoreAllMocks();
}

test("offer another try when the commit arrives after the request failed", async () => {
  vi.spyOn(Api.prototype, "receipt").mockResolvedValue({ state: "ready" });
  const takeBack = vi.spyOn(Api.prototype, "takeBack").mockRejectedValueOnce(new TypeError("offline"))
    .mockResolvedValue({});
  const { close, find, hold, send } = visit("cards");
  try {
    await hold();
    expect(find("Try again")).toBeUndefined();
    send("takeback.committed", { revision: 1 });
    await vi.advanceTimersByTimeAsync(1);
    find("Try again")!.click();
    await vi.advanceTimersByTimeAsync(1);
    expect(takeBack).toHaveBeenCalledTimes(2);
  } finally { leave(close); }
});

test("retry a stopped take-back even if its reply never comes", async () => {
  const receipt = vi.spyOn(Api.prototype, "receipt").mockResolvedValue({ state: "ready" });
  const post = vi.spyOn(Api.prototype, "takeBack").mockReturnValue(new Promise(() => {}));
  const { close, find, hold, send } = visit("cards");
  try {
    await hold();
    expect(post).toHaveBeenCalledOnce();
    receipt.mockResolvedValueOnce({ state: "taking_back" }).mockResolvedValue({ state: "failed" });
    send("takeback.committed", { revision: 1 });
    await vi.advanceTimersByTimeAsync(1);
    expect(find("Try again")).toBeUndefined();
    await vi.advanceTimersByTimeAsync(2000);
    expect(find("Try again")).toBeDefined();
    find("Try again")!.click();
    expect(post).toHaveBeenCalledTimes(2);
  } finally { leave(close); }
});

test("let an incomplete receipt release only its own request", async () => {
  vi.spyOn(Api.prototype, "receipt").mockResolvedValue({ state: "ready", takeback: "incomplete" });
  let finish!: (value: {}) => void;
  const post = vi.spyOn(Api.prototype, "takeBack").mockReturnValueOnce(new Promise(r => { finish = r; }))
    .mockReturnValue(new Promise(() => {}));
  const { close, find, hold, send } = visit("cards");
  try {
    await hold();
    send("takeback.committed", { revision: 1 });
    send("receipt.ready", { status: "incomplete" });
    await vi.advanceTimersByTimeAsync(1);
    find("Open receipt")!.click();
    await vi.advanceTimersByTimeAsync(1);
    const again = find("Try again")!;
    again.click();
    expect(post).toHaveBeenCalledTimes(2);
    finish({});
    await vi.advanceTimersByTimeAsync(1);
    again.click();
    expect(post).toHaveBeenCalledTimes(2);
  } finally { leave(close); }
});

test("retry an incomplete take-back from its receipt, one request at a time", async () => {
  const receipt = vi.spyOn(Api.prototype, "receipt").mockResolvedValue({ state: "ready", takeback: "incomplete" });
  let finish!: (value: {}) => void;
  const takeBack = vi.spyOn(Api.prototype, "takeBack").mockReturnValue(new Promise(r => { finish = r; }));
  const { close, events, find, root, send } = visit("receipt");
  try {
    await vi.advanceTimersByTimeAsync(1);
    expect(root.textContent).toContain("Take-back incomplete");
    const again = find("Try again")!;
    again.click();
    again.click();
    await vi.advanceTimersByTimeAsync(1);
    expect(takeBack).toHaveBeenCalledOnce();
    expect(events).toHaveBeenCalledOnce();
    expect(root.textContent).toContain("Your cards");
    expect(find("Open receipt")).toBeUndefined();
    send("receipt.ready", { status: "complete" });
    finish({});
    await vi.advanceTimersByTimeAsync(1);
    receipt.mockResolvedValue({ state: "done", takeback: "complete" });
    find("Open receipt")!.click();
    await vi.advanceTimersByTimeAsync(1);
    expect(root.textContent).toContain("Take-back complete");
    expect(find("Try again")).toBeUndefined();
  } finally { leave(close); }
});

test("keep the earlier receipt across reloads when a retry fails before any event", async () => {
  vi.spyOn(Api.prototype, "receipt").mockResolvedValue({ state: "failed" });
  const post = vi.spyOn(Api.prototype, "takeBack").mockRejectedValue(new ApiError(503, "busy", "Try again."));
  const { close, find, root } = visit("receipt");
  let stop = close;
  try {
    await vi.advanceTimersByTimeAsync(1);
    find("Try again")!.click();
    await vi.advanceTimersByTimeAsync(1);
    expect(post).toHaveBeenCalledOnce();
    expect(find("Open receipt")).toBeDefined();
    close();
    stop = mount(root);
    find("Open receipt")!.click();
    await vi.advanceTimersByTimeAsync(1);
    expect(root.textContent).toContain("Take-back incomplete");
    expect(find("Try again")).toBeDefined();
  } finally { leave(stop); }
});

test("keep new events when the retry fails after it starts", async () => {
  vi.spyOn(Api.prototype, "receipt").mockResolvedValue({ state: "failed" });
  let drop!: (error: Error) => void;
  vi.spyOn(Api.prototype, "takeBack").mockReturnValue(new Promise((_, reject) => { drop = reject; }));
  const { close, find, send } = visit("receipt");
  try {
    await vi.advanceTimersByTimeAsync(1);
    find("Try again")!.click();
    send("policy.loaded", { helper: "helper-1" });
    await vi.advanceTimersByTimeAsync(1);
    drop(new TypeError("offline"));
    await vi.advanceTimersByTimeAsync(1);
    expect(find("Open receipt")).toBeUndefined();
    expect(find("Try again")).toBeDefined();
    expect(JSON.parse(sessionStorage.getItem("workshop")!).state.after).toBe(1);
  } finally { leave(close); }
});

test("clear another helper's old facts when a live retry starts", async () => {
  vi.spyOn(Api.prototype, "receipt").mockResolvedValue({ state: "failed", takeback: "incomplete" });
  vi.spyOn(Api.prototype, "takeBack").mockResolvedValue({});
  const { close, find, root, send } = visit("cards");
  try {
    send("card.made", { card: "c1", helper: "helper-1" });
    send("takeback.committed", { revision: 1 });
    send("regrant.refused", { helper: "helper-1" });
    send("receipt.ready", { status: "incomplete" });
    await vi.advanceTimersByTimeAsync(1);
    find("Open receipt")!.click();
    await vi.advanceTimersByTimeAsync(1);
    find("Try again")!.click();
    expect(root.textContent).toContain("Refused");
    send("policy.loaded", { helper: "helper-2" });
    await vi.advanceTimersByTimeAsync(1);
    expect(root.textContent).toContain("Has your photo");
    expect(root.textContent).not.toContain("Refused");
  } finally { leave(close); }
});

test("stop every check once the visit is refused", async () => {
  const receipt = vi.spyOn(Api.prototype, "receipt").mockResolvedValue({ state: "ready" });
  const { close, events, find } = visit("cards");
  events.mockRejectedValue(new ApiError(401, "unauthorized", "Start over."));
  try {
    window.dispatchEvent(new Event("offline"));
    window.dispatchEvent(new Event("online"));
    await vi.advanceTimersByTimeAsync(1);
    expect(find("Start over")).toBeTruthy();
    const [checks, streams] = [receipt.mock.calls.length, events.mock.calls.length];
    await vi.advanceTimersByTimeAsync(90_000);
    window.dispatchEvent(new Event("online"));
    await vi.advanceTimersByTimeAsync(1);
    expect(receipt).toHaveBeenCalledTimes(checks);
    expect(events).toHaveBeenCalledTimes(streams);
    expect(find("Start over")).toBeTruthy();
  } finally { leave(close); }
});
