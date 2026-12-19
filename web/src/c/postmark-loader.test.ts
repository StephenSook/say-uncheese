import { expect, test, vi } from "vitest";
import { media } from "./test-support";
import { createPostmarkLoader } from "./postmark-loader";

function stream(length?: number) {
  let pipe!: ReadableStreamDefaultController<Uint8Array>;
  const body = new ReadableStream<Uint8Array>({ start(c) { pipe = c; } });
  return { pipe, response: new Response(body, { headers: length ? { "Content-Length": String(length) } : {} }) };
}

function setup(fetchImpl: typeof fetch, reduce = false) {
  const motion = media(reduce);
  const root = document.createElement("div");
  const onReady = vi.fn(), onSkip = vi.fn();
  let resolve!: () => void;
  const pending = new Promise<void>(done => { resolve = done; });
  const decode = vi.fn(() => pending);
  const items = [{ url: "face", decode }, { url: "paper", decode: async () => {} }];
  const loader = createPostmarkLoader(root, { items, onReady, onSkip, fetchImpl, stallMs: 50 });
  loader.start();
  const bar = root.querySelector<HTMLElement>('[role="progressbar"]')!;
  const status = root.querySelector('[role="status"]')!;
  return { root, loader, resolve, decode, onReady, onSkip, bar, status, motion };
}

test("count bytes per item, cap at 99 until usable, finish once", async () => {
  const a = stream(4), b = stream();
  const s = setup(async url => url === "face" ? a.response : b.response);
  const check = async (n: number) => {
    await vi.advanceTimersByTimeAsync(0);
    expect(s.bar.textContent).toBe(String(n));
    expect(s.bar.getAttribute("aria-valuenow")).toBe(String(n));
  };
  expect(s.bar.getAttribute("aria-valuemin")).toBe("0");
  expect(s.bar.getAttribute("aria-valuemax")).toBe("100");
  await check(0);
  a.pipe.enqueue(Uint8Array.of(1, 2));
  b.pipe.enqueue(Uint8Array.of(9));
  await check(25);
  b.pipe.close();
  await check(75);
  a.pipe.enqueue(Uint8Array.of(3, 4));
  a.pipe.close();
  await check(99);
  expect(s.decode).toHaveBeenCalledWith(Uint8Array.of(1, 2, 3, 4));
  expect(s.onReady).not.toHaveBeenCalled();
  s.resolve();
  await check(100);
  s.loader.retry();
  expect(s.status.textContent).toBe("Ready");
  expect(s.onReady).toHaveBeenCalledOnce();
  s.loader.destroy();
  expect(s.root.children.length).toBe(0);
});

test("stall, retry only unfinished items, ignore late work and release buttons", async () => {
  const fetcher = vi.fn(async () => new Response(Uint8Array.of(1)));
  const s = setup(fetcher, true);
  await vi.advanceTimersByTimeAsync(49);
  expect(s.status.textContent).toBe("Loading");
  expect(s.bar.classList.contains("still")).toBe(true);
  s.motion.set(false);
  expect(s.bar.classList.contains("still")).toBe(false);
  await vi.advanceTimersByTimeAsync(1);
  expect(s.status.textContent).toBe("Still loading. Skip?");
  const button = (text: string) => [...s.root.querySelectorAll("button")].find(b => b.textContent === text)!;
  button("Try again").click();
  expect(fetcher).toHaveBeenCalledTimes(3);
  const skip = button("Skip");
  skip.click();
  s.loader.destroy();
  skip.click();
  s.resolve();
  await vi.advanceTimersByTimeAsync(0);
  expect(s.onSkip).toHaveBeenCalledOnce();
  expect(s.onReady).not.toHaveBeenCalled();
});

test("failed fetch cannot become ready", async () => {
  const s = setup(async () => { throw Error(); });
  await vi.advanceTimersByTimeAsync(50);
  expect(s.status.textContent).toBe("Still loading. Skip?");
  expect(s.onReady).not.toHaveBeenCalled();
  s.loader.destroy();
});
