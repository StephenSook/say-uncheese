import { afterEach, expect, test, vi } from "vitest";
import { Api } from "../api/client";
import type { Tile } from "./flow";
import { receipt } from "./receipt";

const tiles: Tile[] = ["c1", "c2", "c3"].map(id => ({
  id, picture: true, stamps: [], released: id !== "c2",
}));

afterEach(() => { vi.restoreAllMocks(); });

const counts = { N: 4, K: 1, F: 1, pending: 1, unverified: 1, D: 0, S: 2, U: 3, U_changed: 1, U_unknown: 2 };

test("count pending and unverified replacements and keep other items separate", async () => {
  const api = new Api();
  vi.spyOn(api, "receipt").mockResolvedValue({ ...counts, failed: 1, takeback: "complete" });
  const view = await receipt(api, [], new AbortController().signal);
  expect(view.querySelector('[role="alert"]')).toBeNull();
  expect(Array.from(view.children, row => row.textContent)).toEqual([
    "Take-back complete", "cards to rebuild 4", "rebuilt 1", "failed 1", "pending 1", "unverified 1",
    "sent after take-back (demo) 0", "already sent (demo) 2", "other items unchanged 3", "other items changed 1",
    "other items unknown 2",
  ]);
});

test.each([{ N: 2 }, { D: 1 }, { pending: undefined }])("warn above the counts for %j", async bad => {
  const api = new Api();
  const data = { ...counts, ...bad, takeback: "complete" };
  vi.spyOn(api, "receipt").mockResolvedValue(data);
  const view = await receipt(api, [], new AbortController().signal);
  expect(view.firstElementChild?.textContent).toBe("Take-back complete");
  const warning = view.querySelector('[role="alert"]');
  expect(warning?.textContent).toBe("Check this receipt. The counts do not match the take-back rules.");
  expect(warning?.nextElementSibling?.textContent).toBe("cards to rebuild " + data.N);
  expect(view.textContent).toContain("sent after take-back (demo) " + data.D);
  expect(view.textContent).toContain("rebuilt 1");
});

test("finish without a retry when the picture was withdrawn before helpers started", async () => {
  const api = new Api();
  vi.spyOn(api, "receipt").mockResolvedValue({
    state: "failed", takeback: "no_helpers", N: 0, K: 0, F: 0, pending: 0, unverified: 0, D: 0,
  });
  const again = document.createElement("button");
  const view = await receipt(api, [], new AbortController().signal, "incomplete", again);
  expect(view.contains(again)).toBe(false);
  expect(view.firstElementChild?.textContent).toBe("Already taken back");
});

test("keep partial totals visible without treating them as a full ledger", async () => {
  const api = new Api();
  vi.spyOn(api, "receipt").mockResolvedValue({ totals: { rebuilt: 2, already_sent: 1 } });
  const view = await receipt(api, [], new AbortController().signal);
  expect(view.querySelector('[role="alert"]')).toBeTruthy();
  expect(view.textContent).toContain("already sent (demo) 1");
  expect(view.textContent).toContain("rebuilt 2");
});

test("fetch released cards together and keep the wall numbers when one fails", async () => {
  const api = new Api();
  vi.spyOn(api, "receipt").mockResolvedValue({ ...counts, takeback: "complete" });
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
  expect(view.textContent).toContain("already sent (demo) 2");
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
  vi.spyOn(api, "receipt").mockResolvedValue({ ...counts, takeback: "complete" });
  vi.spyOn(api, "card").mockResolvedValue(new Blob(["bytes"], { type: "text/html" }));
  const create = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:card");
  await receipt(api, tiles, new AbortController().signal);
  expect(create.mock.calls.map(([blob]) => (blob as Blob).type)).toEqual(["image/png", "image/png"]);
});
