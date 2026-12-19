import { afterEach, expect, test, vi } from "vitest";
import { Api } from "../api/client";
import { mount } from "./app";
import { advance, initial } from "./flow";

const root = document.createElement("main");
let stop: () => void;
afterEach(() => {
  stop();
  root.remove();
  sessionStorage.clear();
  vi.useRealTimers();
  vi.unstubAllEnvs();
  vi.restoreAllMocks();
});

function start() {
  vi.useFakeTimers();
  document.body.append(root);
  const workshop = { workshop_id: "w".repeat(16), token: crypto.randomUUID() };
  const state = advance(initial, "upload");
  sessionStorage.setItem("workshop", JSON.stringify({ workshop, state }));
  let seq = 0;
  let stream: ReadableStreamDefaultController<Uint8Array>;
  vi.spyOn(Api.prototype, "events").mockImplementation(async () =>
    new ReadableStream({ start(c) { stream = c; } }));
  // The page also checks in while it is visible. Keep fetch for decisions only.
  vi.spyOn(Api.prototype, "receipt").mockRejectedValue(new Error("offline"));
  const post = vi.spyOn(globalThis, "fetch").mockImplementation(async () => Response.json({ approved: true }));
  stop = mount(root);
  async function send(name: string, data: object) {
    const row = { seq: ++seq, name, data, time: new Date().toISOString() };
    stream.enqueue(new TextEncoder().encode(JSON.stringify(row) + "\n"));
    await vi.advanceTimersByTimeAsync(1);
  }
  const ask = (n: number) => send("access.requested", {
    helper: "helper-" + n, request: "request_" + n, method: "GET",
    host: "picture.invalid", path: "/p/drawing", binary: "/bin/fetch",
  });
  return { send, ask, post };
}

function button(text: string) {
  return [...root.querySelectorAll("button")].find(b => b.textContent === text);
}

test("focus Allow first and submit one decision for the selected request", async () => {
  const { ask, post } = start();
  await ask(2);
  expect(root.textContent).toContain("helper-2 wants to fetch your picture");
  expect(document.activeElement).toBe(button("Allow"));
  await ask(2);
  expect(root.querySelectorAll('[role="group"]')).toHaveLength(1);
  button("Allow")!.click();
  await vi.advanceTimersByTimeAsync(1);
  expect(post).toHaveBeenCalledOnce();
  expect(await (post.mock.calls[0]![0] as Request).json()).toEqual({ request: "request_2" });
  expect(button("Allow")).toBeUndefined();
});

test("don't allow and Escape both close without sending approval", async () => {
  const { ask, post } = start();
  await ask(1);
  expect(button("Don't allow")).toBeDefined();
  button("Don't allow")!.click();
  expect(button("Allow")).toBeUndefined();
  await ask(2);
  button("Allow")!.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
  expect(button("Allow")).toBeUndefined();
  expect(post).not.toHaveBeenCalled();
});

test("restore pending decisions and dismiss only the matching request or helper", async () => {
  const { ask, send } = start();
  await ask(1);
  await ask(2);
  stop();
  stop = mount(root);
  expect(root.querySelectorAll('[role="group"]')).toHaveLength(2);
  await send("grant.loaded", { request: "request_1", helper: "helper-1" });
  expect(root.textContent).not.toContain("helper-1");
  expect(root.textContent).toContain("helper-2");
  await send("card.made", { card: "c2", helper: "helper-2" });
  expect(button("Allow")).toBeUndefined();
});

test("retry a network failure but close an expired request", async () => {
  const { ask, post } = start();
  await ask(1);
  post.mockRejectedValueOnce(new Error()).mockResolvedValueOnce(
    Response.json({ error: "request", fix: "Choose a pending request." }, { status: 404 }));
  expect(button("Allow")).toBeDefined();
  button("Allow")!.click();
  await vi.advanceTimersByTimeAsync(1);
  expect(button("Allow")!.disabled).toBe(false);
  button("Allow")!.click();
  await vi.advanceTimersByTimeAsync(1);
  expect(button("Allow")).toBeUndefined();
  expect(root.querySelector('[role="alert"]')?.textContent).toBe("This request expired.");
});

test("disable Allow at the server's default window even after a reload", async () => {
  const { ask, post } = start();
  await ask(1);
  await vi.advanceTimersByTimeAsync(60_000);
  stop();
  stop = mount(root);
  const allow = button("Allow")!;
  await vi.advanceTimersByTimeAsync(59_998);
  expect(allow.disabled).toBe(false);
  await vi.advanceTimersByTimeAsync(1);
  expect(allow.disabled).toBe(true);
  allow.click();
  expect(post).not.toHaveBeenCalled();
});

test("drop only expired prompts from a saved workshop", async () => {
  const { ask } = start();
  await ask(1);
  await vi.advanceTimersByTimeAsync(30_000);
  await ask(2);
  stop();
  vi.setSystemTime(Date.now() + 90_000);
  stop = mount(root);
  expect(root.textContent).not.toContain("helper-1");
  expect(root.textContent).toContain("helper-2");
  const saved = JSON.parse(sessionStorage.getItem("workshop")!);
  expect(saved.state.pending.map((p: { request: string }) => p.request)).toEqual(["request_2"]);
});

test("check the configured deadline on click even if timers have not run", async () => {
  vi.stubEnv("VITE_SAY_UNCHEESE_APPROVAL_TIMEOUT", "5");
  const { ask, post } = start();
  await ask(1);
  vi.setSystemTime(Date.now() + 5000);
  button("Allow")!.click();
  expect(post.mock.calls.length).toBe(0);
});

test("retire expiry timers when the workshop closes", async () => {
  const { ask, post } = start();
  await ask(1);
  post.mockResolvedValueOnce(Response.json({ error: "session", fix: "Start again." }, { status: 403 }));
  button("Allow")!.click();
  await vi.advanceTimersByTimeAsync(120_000);
  expect(button("Start over")).toBeDefined();
  expect(sessionStorage.getItem("workshop") === null).toBe(true);
});

test("let the server decide an approval sent just before expiry", async () => {
  const { ask, post } = start();
  await ask(1);
  let finish!: () => void;
  post.mockReturnValueOnce(new Promise(resolve => {
    finish = () => resolve(Response.json({ approved: true }));
  }));
  button("Allow")!.click();
  await vi.advanceTimersByTimeAsync(120_000);
  finish();
  await vi.advanceTimersByTimeAsync(1);
  expect(root.textContent).not.toContain("expired");
  expect(button("Allow")).toBeUndefined();
});

test("take back while the helpers are still making cards", async () => {
  const { send } = start();
  const take = vi.spyOn(Api.prototype, "takeBack").mockResolvedValue({});
  vi.spyOn(Api.prototype, "receipt").mockResolvedValueOnce({ state: "taking_back" })
    .mockResolvedValue({ state: "granting" });
  await send("workshop.ready", { helpers: ["helper-1"] });
  const hold = async () => {
    const back = button("Hold to take it back")!;
    back.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter" }));
    await vi.advanceTimersByTimeAsync(601);
    back.dispatchEvent(new KeyboardEvent("keyup", { key: "Enter" }));
  };
  expect(button("Hold to take it back")).toBeDefined();
  await hold();
  expect(take).not.toHaveBeenCalled();
  await hold();
  expect(take).toHaveBeenCalledOnce();
});
