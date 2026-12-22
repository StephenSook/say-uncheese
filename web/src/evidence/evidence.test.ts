import { readFileSync } from "node:fs";
import { expect, test, vi } from "vitest";
import { media } from "../c/test-support";

test.each(["/evidence", "/evidence/?plain=1", "/judge"])("%s reads only saved data", async path => {
  media(true, false);
  vi.resetModules();
  vi.doMock("../base/fonts", () => ({}));
  const fetch = vi.fn();
  vi.stubGlobal("fetch", fetch);
  const main = document.createElement("main");
  document.body.append(main);
  history.replaceState(null, "", path);
  try {
    await import("../main");
    await vi.dynamicImportSettled();
    if (path === "/judge") {
      expect(main.querySelectorAll('a[href="/evidence"]')).toHaveLength(1);
    } else {
      expect(main.querySelector("h1")?.textContent).toBe("Evidence");
      const core = "../evidence/core-scene/";
      const { run } = JSON.parse(readFileSync(core + "GATE.json", "utf8"));
      const rows = JSON.parse(readFileSync(core + run + "/records.json", "utf8"));
      const decisions = rows.filter(({ record }: { record: { event: string } }) =>
        record.event === "regrant.refused");
      expect(decisions.length).toBeGreaterThan(0);
      expect(main.querySelectorAll('#helpers [role="list"] > [role="listitem"] p')).toHaveLength(decisions.length);
      const grants = [...main.querySelectorAll('#grants [role="list"] > [role="listitem"]')];
      expect(grants).toHaveLength(decisions.length);
      for (const { record } of decisions) {
        expect(main.querySelector("#helpers")?.textContent).toContain(record.evidence.guard.request_id);
        const name = record.helper.replace("helper-", "Helper ");
        const article = grants.find(item => item.querySelector("h3")?.textContent === name);
        const binding = record.evidence.bindings.find((b: { layer: string }) => b.layer === "approver");
        expect(article?.textContent).toContain(binding.picture_path);
        expect(article?.textContent).toContain("Photo grant removed");
        expect(article?.textContent).toContain("Denied by OpenShell (network policy)");
        const index = rows.findIndex((entry: { record: unknown }) => entry.record === record);
        expect(article?.textContent).toContain("records.json[" + index + "]");
      }
    }
    expect(fetch).not.toHaveBeenCalled();
  } finally {
    window.dispatchEvent(new Event("pagehide"));
    history.replaceState(null, "", "/");
    vi.doUnmock("../base/fonts");
  }
});

test("the comparison keeps the recorded counts and the unmeasured state separate", async () => {
  const { comparison } = await vi.importActual<typeof import("./evidence")>("./evidence");
  const data = JSON.parse(readFileSync("../tests/meta/fixtures/e2/20261222T050000.000000Z/summary.json", "utf8"));
  const pair = comparison(data);
  expect(pair.querySelectorAll("article")).toHaveLength(data.paths.length);
  for (const [index, path] of data.paths.entries()) {
    const group = pair.querySelectorAll("article")[index]!;
    expect(group.textContent).toContain(path.path);
    expect(group.textContent).toContain("our gateway guard");
    const counts = Array.from(group.querySelectorAll("li"), item => item.textContent);
    expect(counts).toHaveLength(Object.keys(path.arms).length);
    for (const [i, key] of Object.keys(path.arms).entries()) {
      const arm = path.arms[key];
      expect(counts[i]).toContain(arm.regranted + " of " + arm.attempts);
      expect(counts[i]).toContain(arm.refused + " refused · " + arm.unclear + " unclear");
    }
  }
  expect(comparison(null).textContent).toContain("Not measured yet");
  expect(comparison(null).textContent).not.toMatch(/\d/);
});
