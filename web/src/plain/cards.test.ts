import { expect, test, vi } from "vitest";
import { Api } from "../api/client";
import type { WorkshopEvent } from "../api/events";
import { wall } from "./cards";
import { initial, receive, type State } from "./flow";
import { receipt } from "./receipt";

const release = ["card.released", { card: "c1", recipient: "mock-recipient" }] as const;
const commit = ["takeback.committed", { revision: 1 }] as const;
const cut = ["download.cut", { helper: "helper-1" }] as const;
const rebuilt = ["card.rebuilt", { card: "c9", replaces: "c1" }] as const;
const failed = ["card.not_rebuilt", { card: "c9", replaces: "c1", reason: "failed" }] as const;

test("show Not made until take-back replaces the failed card in its own slot", () => {
  const view = wall();
  let state = initial;
  function send(name: WorkshopEvent["name"], data: Record<string, unknown>) {
    state = receive(state, { seq: state.after + 1, time: "", name, data });
    view.show(state.tiles);
  }
  const fields = { card: "c1", helper: "helper-1" };
  send("card.queued", { ...fields, picture: true });
  send("access.requested", { helper: fields.helper, request: "request1" });
  send("card.failed", fields);
  expect(state.pending).toEqual([]);
  send("card.made", { ...fields, card: "c2" });
  send(...commit);
  send(...cut);
  expect(view.list.firstElementChild?.textContent).toContain("Not made");
  expect(state.tiles[0]).toMatchObject({ picture: false, released: false, stamps: ["Not made"] });
  send(...rebuilt);
  expect(state.tiles.map(t => [t.id, t.stamps])).toEqual([
    ["c9", ["Rebuilt"]], ["c2", ["Has your photo", "Stopped by OpenShell"]],
  ]);
});

test.each([
  ["cut after release", [release, commit, cut]],
  ["rebuild after release", [release, commit, rebuilt]],
  ["failed rebuild after release", [release, commit, failed]],
  ["release after early cut", [cut, release]],
  ["release after committed cut", [commit, cut, release]],
  ["release after rebuild", [commit, rebuilt, release]],
  ["release after failed rebuild", [commit, failed, release]],
] as const)("keep one sent original on the wall for %s", (_, sequence) => {
  const view = wall();
  let state = initial;
  function show(name: WorkshopEvent["name"], data: Record<string, unknown>) {
    state = receive(state, { seq: state.after + 1, time: "", name, data });
    view.show(state.tiles);
  }
  show("card.made", { card: "c1", helper: "helper-1" });
  for (const [name, data] of sequence) show(name, data);
  expect(state.tiles).toMatchObject([{ id: "c1", released: true, picture: true, stamps: ["Has your photo"] }]);
  expect(view.list.children).toHaveLength(1);
  expect(view.list.querySelector('[data-card="c1"]')?.textContent).toContain("Sent (demo)");
  expect(view.list.querySelectorAll("[data-stamp]")).toHaveLength(1);
});

test("replace the right card in place without replaying the helper's stamps", () => {
  const view = wall();
  let state: State = initial;
  for (const card of ["c1", "c2"]) {
    state = receive(state, { seq: state.after + 1, time: "", name: "card.made",
      data: { card, helper: "helper-1" } });
  }
  state = receive(state, { seq: 3, time: "", name: "takeback.committed", data: { revision: 1 } });
  state = receive(state, { seq: 4, time: "", name: "download.cut", data: { helper: "helper-1" } });
  view.show(state.tiles);
  const action = view.list.querySelector('[data-stamp="Stopped by OpenShell"]');
  expect(action).toBeTruthy();
  state = receive(state, { seq: 5, time: "", name: "card.rebuilt", data: { card: "c3", replaces: "c1" } });
  view.show(state.tiles);
  expect(view.list.children).toHaveLength(2);
  const first = view.list.firstElementChild!;
  expect(first.textContent).toContain("c3");
  expect(first.textContent).toContain("Rebuilt");
  expect(first.contains(action)).toBe(true);
  expect(view.list.lastElementChild!.textContent).toContain("c2");
});

test.each([
  ["no_helpers", "No helper started"],
  ["superseded", "Replaced"],
  ["incomplete", "Take-back incomplete"],
  ["complete", "Take-back complete"],
  ["already_taken_back", "Already taken back"],
])("show the %s result above the totals", async (status, message) => {
  const api = new Api();
  vi.spyOn(api, "receipt").mockResolvedValue({ N: 0, K: 0, F: 0, pending: 0, unverified: 0, D: 0 });
  const state = receive(initial, { seq: 1, time: "", name: "receipt.ready", data: { status } });
  const section = await receipt(api, state.tiles, new AbortController().signal, state.status);
  expect(section.firstElementChild?.textContent).toBe(message);
  expect(section.querySelector('[role="alert"]')).toBeNull();
});
