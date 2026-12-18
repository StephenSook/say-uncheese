import { expect, test, vi } from "vitest";
import { Api } from "../api/client";
import { mount } from "./app";
import { advance, initial } from "./flow";

test("restore the wall and cursor together and link only released cards with local URLs", async () => {
  const workshop = { workshop_id: "w".repeat(16), token: crypto.randomUUID() };
  const state = advance(advance(initial, "upload"), "grant");
  sessionStorage.setItem("workshop", JSON.stringify({ workshop, state }));
  const root = document.createElement("main");
  const cursor: number[] = [];
  const events = vi.spyOn(Api.prototype, "events").mockImplementation(async (after) => {
    cursor.push(after);
    return new ReadableStream({ start(c) {
      const names = after ? ["takeback.committed", "card.rebuilt", "receipt.ready"]
        : ["card.made", "card.released"];
      names.forEach((name, i) => {
        const event = { seq: after + i + 1, name, time: new Date().toISOString(), data: { card_id: "one" } };
        c.enqueue(new TextEncoder().encode(JSON.stringify(event) + "\n"));
      });
    } });
  });
  vi.spyOn(Api.prototype, "receipt").mockResolvedValue({ totals: { rebuilt: 1 } });
  vi.spyOn(Api.prototype, "card").mockResolvedValue(new Blob());
  const url = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:card");
  const stop = mount(root);
  await vi.waitFor(() => expect(root.textContent).toContain("Has your photo"));
  stop();
  const close = mount(root);
  await vi.waitFor(() => expect(root.textContent).toContain("Open receipt"));
  expect(root.querySelectorAll("li")).toHaveLength(1);
  expect(root.textContent).toContain("Rebuilt");
  expect(events).toHaveBeenCalledTimes(2);
  expect(cursor).toEqual([0, 2]);
  root.querySelector("button")!.click();
  await vi.waitFor(() => expect(root.querySelector("a")?.href).toBe("blob:card"));
  expect(root.textContent).toMatch(/rebuilt.*1/i);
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
  vi.spyOn(Api.prototype, "receipt").mockResolvedValue({ totals: { rebuilt: 1 } });
  const events = vi.spyOn(Api.prototype, "events").mockImplementation(async (after) =>
    new ReadableStream({ start(c) {
      const names = after ? ["card.rebuilt", "receipt.ready"] : ["card.made", "takeback.committed"];
      names.forEach((name, i) => {
        const row = { seq: after + i + 1, name, time: new Date().toISOString(), data: { card: "a" } };
        c.enqueue(new TextEncoder().encode(JSON.stringify(row) + "\n"));
      });
    } }));
  vi.useFakeTimers();
  const close = mount(root);
  root.querySelector("button")!.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter" }));
  vi.advanceTimersByTime(600);
  await vi.advanceTimersByTimeAsync(1);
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
