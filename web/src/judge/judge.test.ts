import { expect, test, vi } from "vitest";
import { media } from "../c/test-support";
import { mount } from "./judge";

const saved = {
  id: "sample", build: "a".repeat(40), day: "2026-12-01",
  helper: { tool: "exec", command: "run <example>", method: "GET", path: "/p/<photo>" },
  push: { sent: 250, arrived: 240, size: 1000, finished: false },
  withhold: { sent: 1000, arrived: 1000, size: 1000, finished: true },
  takebackMs: 100, closedMs: 8511, elapsedMs: 8411,
  captured: 7, current: 8, message: "  <img src=x>\n &amp;  ",
  loads: [
    { hash: "abcdef012345", version: 4, inCut: false, when: "start", sameAsStart: false },
    { hash: "123456789abc", generation: 6, inCut: false, when: "before", sameAsStart: false },
    { hash: "abcdef012345", inCut: true, when: "after", sameAsStart: true },
  ],
  event: "deny", denial: "Refused <b>again</b>",
  cutLayer: "openshell_network", retryLayer: "openshell_http",
  receipt: { N: 3, K: 2, F: 1, failed: 1, pending: 0, unverified: 0, S: 1, U: 2, U_changed: 0, U_unknown: 0, D: 0 },
};

function render(run: typeof saved | null = saved) {
  media(true, false);
  const page = document.createElement("main");
  const close = mount(page, run);
  return { page, close };
}

test("the helper's command and photo request precede the app's proof", () => {
  const { page, close } = render();
  try {
    const groups = page.querySelectorAll(".judge > section");
    const [helper, proof] = [...groups];
    expect(helper?.querySelector("h2")?.textContent).toBe("The helper's steps");
    expect(helper?.textContent).toContain(saved.helper.tool);
    expect(helper?.textContent).toContain(saved.helper.command);
    expect(helper?.textContent).toContain(saved.helper.method + " " + saved.helper.path);
    expect(helper?.querySelector("example, photo")).toBeNull();
    expect(proof?.querySelector("h2")?.textContent).toBe("What we proved");
    expect(proof?.querySelector("#cards")?.textContent).toContain("It does not prove when a card reached a person.");
    expect([...proof!.querySelectorAll("section[id]")].map(section => section.id))
      .toEqual(["stopped", "blocked", "cards", "limits"]);
  } finally { close(); }
});

test("the helper's command wraps only between words, and copies whole", () => {
  const command = "cd skills/make-card && python3 make_card.py --job card-1 --recipe globe-v1";
  const { page, close } = render({ ...saved, helper: { ...saved.helper, command } });
  try {
    const [step, request] = [...page.querySelectorAll(".judge > section")[0]!.querySelectorAll("pre")];
    expect(step?.textContent).toBe(command);
    expect([...step!.querySelectorAll(".word")].map(word => word.textContent)).toEqual(command.split(" "));
    expect(request?.textContent).toBe(saved.helper.method + " " + saved.helper.path);
    expect(request?.querySelectorAll(".word")).toHaveLength(2);
  } finally { close(); }
});

test("each refusal names its own layer", () => {
  const { page, close } = render();
  try {
    expect(page.querySelector("#stopped")?.textContent).toContain("Stopped by OpenShell network");
    expect(page.querySelector("#blocked")?.textContent).toContain("Stopped by OpenShell HTTP");
  } finally { close(); }
});

test("policy loads keep the cut generations separate from the hashes", () => {
  const { page, close } = render();
  try {
    const loads = page.querySelectorAll("#stopped li");
    expect([...loads].map(li => li.textContent)).toEqual([
      "At start · Version 4 · abcdef012345",
      "Before take-back · Generation 6 · 123456789abc",
      "After take-back · abcdef012345 · Same as start · In cut record",
    ]);
    expect(page.querySelector("#stopped")?.textContent).toContain("Policy generation 7 → 8");
  } finally { close(); }
});

test.each([
  ["stopped", "The photo stopped"],
  ["blocked", "It stays blocked"],
  ["cards", "The cards came back"],
  ["limits", "Not covered"],
])("the proof has one #%s section", (id, title) => {
  const { page, close } = render();
  try {
    const matches = page.querySelectorAll("#" + id);
    expect(matches).toHaveLength(1);
    expect(matches[0]!.matches("section")).toBe(true);
    expect(matches[0]!.querySelector("h2")?.textContent).toBe(title);
  } finally { close(); }
});

test("the proof ends with what it does not cover, before the commands", () => {
  const { page, close } = render();
  try {
    const limits = page.querySelector("#limits")!;
    const items = [...limits.querySelectorAll("li")].map(li => li.textContent);
    expect(items).toHaveLength(4);
    expect(items[0]).toContain("already gone out stays out");
    expect(limits.compareDocumentPosition(page.querySelector("#cards")!) & Node.DOCUMENT_POSITION_PRECEDING).toBeTruthy();
    expect(limits.nextElementSibling?.matches("section, div, pre")).toBe(true);
  } finally { close(); }
});

test("a page without a saved run has no limits section", () => {
  const { page, close } = render(null);
  try { expect(page.querySelector("#limits")).toBeNull(); } finally { close(); }
});

test("scroll the mounted section into view instantly and ignore unknown fragments", () => {
  const scroll = vi.fn();
  const original = Element.prototype.scrollIntoView;
  Element.prototype.scrollIntoView = scroll;
  const root = document.createElement("main");
  document.body.append(root);
  media(true, false);
  try {
    history.replaceState(null, "", "/judge#blocked");
    const close = mount(root, saved);
    close();
    history.replaceState(null, "", "/judge#nothing");
    mount(root, saved)();
    expect(scroll).toHaveBeenCalledExactlyOnceWith({ behavior: "instant" });
    expect(scroll.mock.contexts[0]).toHaveProperty("id", "blocked");
  } finally {
    history.replaceState(null, "", "/");
    Element.prototype.scrollIntoView = original;
  }
});

test("both transfers use the same zero and full size", () => {
  const { page, close } = render();
  try {
    const bars = [...page.querySelectorAll("meter")];
    expect(bars.map(b => [b.min, b.max, b.value])).toEqual([[0, 1000, 250], [0, 1000, 1000]]);
  } finally { close(); }
});

test("the short transfer belongs to the new policy", () => {
  const { page, close } = render();
  try {
    const labels = [...page.querySelectorAll("label")];
    expect(labels).toHaveLength(2);
    expect(labels[0]!.textContent).toMatch(/^New policyStopped250 bytes sent · 240 arrived$/);
    expect(labels[0]!.querySelector("meter")?.value).toBe(250);
    const parts = labels.map(l => l.querySelector("meter")!.style.getPropertyValue("--part"));
    expect(parts).toEqual(["25%", "100%"]);
    expect(labels[1]!.textContent).toMatch(/^Policy held backFinished1,000 bytes sent · 1,000 arrived$/);
    expect(labels[1]!.querySelector("meter")?.value).toBe(1000);
  } finally { close(); }
});

test("without a gate there are only links and no result", () => {
  const { page, close } = render(null);
  try {
    expect(page.textContent).not.toMatch(/\d|stopped|blocked|came back|saved run/i);
    expect(page.querySelector("pre, meter, dl")).toBeNull();
    expect(page.querySelector('a[href="/"]')).toBeTruthy();
    expect(page.querySelector('a[href$="/docs/EVIDENCE.md"]')).toBeTruthy();
  } finally { close(); }
});

test("show literal log text, the app's retry and the prior send", () => {
  const { page, close } = render();
  try {
    expect(page.querySelector("#stopped pre")?.textContent).toBe(saved.message);
    expect(page.querySelector("pre img, pre b")).toBeNull();
    expect(page.textContent).toContain(saved.denial);
    expect(page.textContent).toContain("8.4 seconds after take-back");
    expect(page.textContent).toContain("The app asked again from inside the sandbox.");
    expect(page.textContent).toContain("OpenShell deny");
    const sent = [...page.querySelectorAll("dt")].find(label => label.textContent === "Already sent (demo)");
    expect(sent?.nextElementSibling?.textContent).toBe("1");
    expect(page.querySelector("code")?.textContent).toBe([
      "git clone https://github.com/StephenSook/say-uncheese.git",
      "cd say-uncheese",
      "python3 -I -B eval/core_scene.py --verify evidence/core-scene/sample",
    ].join("\n"));
    const raw = [...page.querySelectorAll("a")].map(a => a.href);
    for (const file of ["run", "records", "receipt", "controls"]) {
      expect(raw).toContain("https://github.com/StephenSook/say-uncheese/blob/main/evidence/core-scene/sample/" + file + ".json");
    }
    expect(raw).toContain("https://github.com/StephenSook/say-uncheese/commit/" + saved.build);
  } finally { close(); }
});

test.each(["/judge", "/judge/?plain=1"])("%s never starts a visit", async path => {
  media(true, false);
  vi.resetModules();
  vi.doMock("../base/fonts", () => ({}));
  const fetch = vi.fn();
  vi.stubGlobal("fetch", fetch);
  document.body.append(document.createElement("main"));
  history.replaceState(null, "", path);
  try {
    await import("../main");
    await vi.dynamicImportSettled();
    expect(document.querySelector("h1")?.textContent).toBe("The proof");
    expect(document.querySelector("canvas")).toBeNull();
    expect(fetch).not.toHaveBeenCalled();
  } finally {
    window.dispatchEvent(new Event("pagehide"));
    history.replaceState(null, "", "/");
    vi.doUnmock("../base/fonts");
  }
});

test("the links name their records and copy gives the whole command block", async () => {
  const { page, close } = render();
  const writeText = vi.fn().mockResolvedValue(undefined);
  vi.stubGlobal("navigator", { clipboard: { writeText } });
  try {
    const links = [...page.querySelectorAll("a")].filter(a => a.textContent === "Raw record");
    expect(links.map(a => a.ariaLabel)).toEqual([
      "Raw record, The helper's steps",
      "Raw record, The photo stopped", "Raw record, It stays blocked", "Raw record, The cards came back",
    ]);
    const button = page.querySelector("button")!;
    button.click();
    await Promise.resolve();
    expect(writeText).toHaveBeenCalledWith(page.querySelector("code")!.textContent);
    expect(button.textContent).toBe("Copied");
  } finally { close(); }
});
