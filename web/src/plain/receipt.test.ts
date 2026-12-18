import { afterEach, expect, test, vi } from "vitest";
import { Api } from "../api/client";
import type { Tile } from "./flow";
import { receipt } from "./receipt";

const tiles: Tile[] = ["c1", "c2", "c3"].map(id => ({
  id, picture: true, stamps: [], released: id !== "c2",
}));

afterEach(() => { vi.restoreAllMocks(); });

test("fetch released cards together and keep the wall numbers when one fails", async () => {
  const api = new Api();
  vi.spyOn(api, "receipt").mockResolvedValue({ totals: { already_sent: 2 }, takeback: "complete" });
  let reject!: (error: Error) => void;
  const slow = new Promise<Blob>((_, fail) => { reject = fail; });
  const card = vi.spyOn(api, "card").mockReturnValueOnce(slow).mockResolvedValue(new Blob(["png"]));
  const create = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:third");
  const revoke = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
  const page = new AbortController();
  const result = receipt(api, tiles, page.signal);
  await vi.waitFor(() => expect(card.mock.calls).toEqual([["c1"], ["c3"]]));
  reject(new Error("offline"));
  const view = await result;
  expect(view.textContent).toContain("already sent 2");
  expect(view.textContent).toContain("Card 1 unavailable");
  expect(view.querySelectorAll("a")).toHaveLength(1);
  expect(view.querySelector("a")?.textContent).toBe("Open card 3");
  expect(view.querySelector("a")?.href).toBe("blob:third");
  expect(create).toHaveBeenCalledOnce();
  page.abort();
  expect(revoke).toHaveBeenCalledWith("blob:third");
});

test("give every local link a PNG type regardless of the response type", async () => {
  const api = new Api();
  vi.spyOn(api, "receipt").mockResolvedValue({ takeback: "complete" });
  vi.spyOn(api, "card").mockResolvedValue(new Blob(["bytes"], { type: "text/html" }));
  const create = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:card");
  await receipt(api, tiles, new AbortController().signal);
  expect(create.mock.calls.map(([blob]) => (blob as Blob).type)).toEqual(["image/png", "image/png"]);
});
