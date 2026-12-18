import { expect, test, vi } from "vitest";
import { Api } from "../api/client";
import { wall } from "./cards";
import { initial, receive, type State } from "./flow";
import { receipt } from "./receipt";

test("replace the right card in place without replaying the helper's stamps", () => {
  const view = wall();
  let state: State = initial;
  for (const card of ["c1", "c2"]) {
    state = receive(state, { seq: state.after + 1, time: "", name: "card.made",
      data: { card, helper: "helper-1" } });
  }
  state = receive(state, { seq: 3, time: "", name: "download.cut", data: { helper: "helper-1" } });
  view.show(state.tiles);
  const action = view.list.querySelector('[data-stamp="Stopped by OpenShell"]');
  expect(action).toBeTruthy();
  state = receive(state, { seq: 4, time: "", name: "card.rebuilt", data: { card: "c3", replaces: "c1" } });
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
  ["superseded", "Take-back incomplete"],
  ["incomplete", "Take-back incomplete"],
  ["complete", ""],
  ["already_taken_back", ""],
])("show the %s result above the totals", async (status, message) => {
  const api = new Api();
  vi.spyOn(api, "receipt").mockResolvedValue({ totals: { rebuilt: 0 } });
  const state = receive(initial, { seq: 1, time: "", name: "receipt.ready", data: { status } });
  const section = await receipt(api, state.tiles, new AbortController().signal, state.status);
  expect(Array.from(section.children, row => row.textContent)).toEqual([message, "rebuilt 0"].filter(Boolean));
});
