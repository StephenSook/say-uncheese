// @vitest-environment node
import { afterEach, expect, test, vi } from "vitest";
import { Api } from "./client";
import { follow, parseEvent } from "./events";

const session = { workshop_id: "w".repeat(16), token: crypto.randomUUID() };
const line = (seq: number, fields = {}) =>
  JSON.stringify({ seq, name: "card.queued", data: { card: "❄" }, time: new Date().toISOString(), ...fields }) + "\n";

afterEach(() => { vi.useRealTimers(); });

test("recognize card.failed", () => {
  expect(parseEvent(line(1, { name: "card.failed" }))?.name).toBe("card.failed");
});

test("read split UTF-8 and recover a torn line, duplicates and gaps from the last event", async () => {
  vi.useFakeTimers();
  const bytes = new TextEncoder().encode(line(1) + line(2).slice(0, 5));
  const split = bytes.indexOf(0xe2) + 1;
  let part = 0;
  const torn = new ReadableStream({
    pull(c) {
      if (!part++) c.enqueue(bytes.slice(0, split));
      else if (part === 2) c.enqueue(bytes.slice(split));
      else c.error(new Error("dropped"));
    },
  });
  const replies = [new Response(torn), new Response(line(1) + line(3)),
    new Response(line(2)), new Response(line(3).trim())];
  const cursors: string[] = [];
  const api = new Api(session, "http://localhost", async request => {
    cursors.push(new URL(request.url).search);
    return replies.shift()!;
  });
  const stop = new AbortController();
  const seen: number[] = [];
  const result = follow(api, { after: 0, signal: stop.signal, onEvent(event) {
    expect(event.data.card).toBe("❄");
    seen.push(event.seq);
    if (event.seq === 3) stop.abort();
  } });
  await vi.advanceTimersByTimeAsync(2000);
  expect(seen).toEqual([1, 2, 3]);
  expect(cursors).toEqual([0, 1, 1, 2].map(n => "?after=" + n + "&wait=20"));
  await result;
});

test.each([401, 403, 404, 410])("report %i without retry", async status => {
  const error = { error: "session", fix: "Open a workshop." };
  const fetch = vi.fn(async () => Response.json(error, { status: 401 }))
    .mockResolvedValueOnce(Response.json(error, { status }));
  const api = new Api(session, "http://localhost", fetch);
  await expect(follow(api, { after: 9, signal: new AbortController().signal, onEvent: vi.fn() }))
    .rejects.toMatchObject({ status, ...error });
  expect(fetch).toHaveBeenCalledTimes(1);
});

test("skip new event names in order and replay gaps and malformed lines", async () => {
  vi.useFakeTimers();
  const stop = new AbortController();
  const unknown = (seq: number) => line(seq, { name: "future.event" });
  const replies = [
    unknown(1) + line(2) + unknown(4),
    "{\n" + line(3),
    line(3, { data: null }),
    unknown(3),
    line(4),
  ];
  const cursors: number[] = [];
  const api = new Api(session, "http://localhost", async request => {
    cursors.push(Number(new URL(request.url).searchParams.get("after")));
    return new Response(replies.shift());
  });
  const seen: number[] = [];
  const result = follow(api, { after: 0, signal: stop.signal, onEvent(event) {
    seen.push(event.seq);
    if (event.seq === 4) stop.abort();
  } });
  await vi.advanceTimersByTimeAsync(5000);
  stop.abort();
  await result;
  expect(cursors).toEqual([0, 2, 2, 2, 3]);
  expect(seen).toEqual([2, 4]);
});

test.each([
  ["missing time", { time: undefined }],
  ["bad time", { time: "today" }],
  ["impossible date", { time: "2026-02-30T12:00:00Z" }],
  ["hour 24", { time: "2026-12-18T24:00:00Z" }],
  ["minute 60", { time: "2026-12-18T12:60:00Z" }],
  ["month 13", { time: "2026-13-01T12:00:00Z" }],
  ["bad offset", { time: "2026-12-18T12:00:00+24:00" }],
  ["null data", { data: null }],
  ["extra key", { extra: true }],
] as const)("replay an unknown event with %s from the same cursor", async (_, fields) => {
  vi.useFakeTimers();
  const stop = new AbortController();
  const cursors: string[] = [];
  const api = new Api(session, "http://localhost", async request => {
    cursors.push(new URL(request.url).search);
    return new Response(cursors.length === 1
      ? line(2, { name: "future.event", ...fields }) + line(3)
      : line(2));
  });
  const onSkip = vi.fn();
  const seen: number[] = [];
  const result = follow(api, { after: 1, signal: stop.signal, onSkip, onEvent(event) {
    seen.push(event.seq);
    stop.abort();
  } });
  await vi.advanceTimersByTimeAsync(500);
  stop.abort();
  await result;
  expect(cursors).toEqual(["?after=1&wait=20", "?after=1&wait=20"]);
  expect(onSkip).not.toHaveBeenCalled();
  expect(seen).toEqual([2]);
});

test.each([false, true])("quiet long polls stay healthy (explicit zero length: %s)", async explicit => {
  vi.useFakeTimers();
  const stop = new AbortController();
  const onStall = vi.fn();
  let polls = 0;
  const api = new Api(session, "http://localhost", async () => {
    await new Promise(resolve => setTimeout(resolve, 20000));
    polls++;
    return explicit ? new Response(null, { headers: { "Content-Length": "0" } }) : new Response("");
  });
  const result = follow(api, { after: 0, signal: stop.signal, onStall, onEvent: vi.fn() });
  await vi.advanceTimersByTimeAsync(240000);
  stop.abort();
  await vi.advanceTimersByTimeAsync(20000);
  await result;
  expect(polls).toBeGreaterThanOrEqual(9);
  expect(onStall).not.toHaveBeenCalled();
});

test("signal a stall once after three failed requests and clear it on the next clean reply", async () => {
  vi.useFakeTimers();
  const stop = new AbortController();
  const replies = [null, null, "", null, null, null, "", null, line(1) + line(2)];
  const api = new Api(session, "http://localhost", async () => {
    const body = replies.shift();
    if (body == null) throw new Error("offline");
    return new Response(body);
  });
  const onStall = vi.fn();
  const result = follow(api, { after: 0, signal: stop.signal, onStall, onEvent(event) {
    if (event.seq === 2) stop.abort();
  } });
  await vi.advanceTimersByTimeAsync(3499);
  expect(onStall).not.toHaveBeenCalled();
  await vi.advanceTimersByTimeAsync(1);
  expect(onStall.mock.calls).toEqual([[true]]);
  await vi.advanceTimersByTimeAsync(1999);
  expect(onStall.mock.calls).toEqual([[true]]);
  await vi.advanceTimersByTimeAsync(1);
  expect(onStall.mock.calls).toEqual([[true], [false]]);
  await vi.advanceTimersByTimeAsync(20000);
  stop.abort();
  await result;
  expect(onStall.mock.calls).toEqual([[true], [false]]);
});

test.each([
  ["non-OK reply", () => new Response("", { status: 503 })],
  ["torn stream", () => new Response(new ReadableStream({ start(c) { c.error(new Error("dropped")); } }))],
  ["gap", () => new Response(line(2))],
  ["malformed line", () => new Response("{\n")],
] as const)("count each %s after a quiet poll", async (_, fail) => {
  vi.useFakeTimers();
  const stop = new AbortController();
  const replies = [new Response(""), fail(), fail(), fail(), new Response(line(1))];
  const api = new Api(session, "http://localhost", async () => replies.shift()!);
  const onStall = vi.fn();
  const result = follow(api, { after: 0, signal: stop.signal, onStall, onEvent: () => stop.abort() });
  await vi.advanceTimersByTimeAsync(1999);
  expect(onStall).not.toHaveBeenCalled();
  await vi.advanceTimersByTimeAsync(1);
  expect(onStall.mock.calls).toEqual([[true]]);
  await vi.advanceTimersByTimeAsync(4000);
  stop.abort();
  await result;
  expect(onStall.mock.calls).toEqual([[true], [false]]);
});

test("reconnect half a second after a clean poll, however long the workshop was quiet", async () => {
  vi.useFakeTimers();
  const stop = new AbortController();
  const calls: number[] = [];
  const api = new Api(session, "http://localhost", async () => {
    calls.push(Date.now());
    return new Response("");
  });
  const result = follow(api, { after: 0, signal: stop.signal, onEvent: vi.fn() });
  await vi.advanceTimersByTimeAsync(10000);
  stop.abort();
  await result;
  const gaps = calls.slice(1).map((time, i) => time - calls[i]!);
  expect(gaps.length).toBeGreaterThanOrEqual(19);
  expect(new Set(gaps)).toEqual(new Set([500]));
});

test("signal a stall exactly once through a long outage", async () => {
  vi.useFakeTimers();
  const stop = new AbortController();
  let polls = 0;
  const api = new Api(session, "http://localhost", async () => {
    polls++;
    throw new Error("offline");
  });
  const onStall = vi.fn();
  const result = follow(api, { after: 0, signal: stop.signal, onStall, onEvent: vi.fn() });
  await vi.advanceTimersByTimeAsync(60000);
  stop.abort();
  await result;
  expect(polls).toBeGreaterThanOrEqual(8);
  expect(onStall.mock.calls).toEqual([[true]]);
});

test("cap retry delays and cancel a pending backoff", async () => {
  vi.useFakeTimers();
  const stop = new AbortController();
  const fetch = vi.fn(async () => { throw new Error("offline"); });
  const result = follow(new Api(session, "http://localhost", fetch), {
    after: 0, signal: stop.signal, onEvent: vi.fn(),
  });
  for (const delay of [500, 1000, 2000, 4000, 5000, 5000]) {
    const calls = fetch.mock.calls.length;
    await vi.advanceTimersByTimeAsync(delay - 1);
    expect(fetch).toHaveBeenCalledTimes(calls);
    await vi.advanceTimersByTimeAsync(1);
    expect(fetch).toHaveBeenCalledTimes(calls + 1);
  }
  stop.abort();
  await result;
  expect(vi.getTimerCount()).toBe(0);
});

test("abort an open reader", async () => {
  const stop = new AbortController();
  const cancel = vi.fn();
  const api = new Api(session, "http://localhost", async () => new Response(new ReadableStream({
    start(c) { c.enqueue(new TextEncoder().encode(line(1) + line(2))); }, cancel,
  })));
  const onEvent = vi.fn(() => stop.abort());
  await follow(api, { after: 0, signal: stop.signal, onEvent });
  expect(cancel).toHaveBeenCalledOnce();
  expect(onEvent).toHaveBeenCalledOnce();
});

test("accept the times the server writes and reject impossible calendar dates", () => {
  // The first two were written by Python's datetime.now(UTC).isoformat(), as the server does.
  for (const time of ["2026-12-19T01:04:55.492657+00:00", "2026-12-19T01:04:55+00:00", "2028-02-29T12:00:00Z", "2026-12-18T12:00:00-05:30"]) {
    expect(parseEvent(line(1, { time }))?.seq, time).toBe(1);
  }
  for (const time of ["2027-02-29T12:00:00Z", "2026-04-31T12:00:00Z", "2026-12-00T12:00:00Z"]) {
    expect(parseEvent(line(1, { time })), time).toBeUndefined();
  }
});

test("reject events outside the contract", () => {
  expect(parseEvent(line(1))?.seq).toBe(1);
  for (const bad of [{ seq: 0 }, { seq: 2.5 }, { name: "unknown" }, { data: [] },
    { data: null }, { time: "today" }, { extra: true }, { name: undefined }]) {
    expect(parseEvent(line(1, bad))).toBeUndefined();
  }
  expect(parseEvent("{")).toBeUndefined();
});
