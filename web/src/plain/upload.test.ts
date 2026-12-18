import { Blob as NodeBlob } from "node:buffer";
import { webcrypto } from "node:crypto";
import { afterEach, expect, test, vi } from "vitest";
import { Api, ApiError } from "../api/client";
import * as png from "../api/png";
import { mount } from "./app";
import { advance, initial } from "./flow";

const root = document.createElement("main");
const workshop = { workshop_id: "w".repeat(16), token: crypto.randomUUID() };
let stop: () => void;

afterEach(() => {
  stop();
  sessionStorage.clear();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function start() {
  vi.stubGlobal("crypto", webcrypto);
  vi.stubGlobal("Blob", NodeBlob);
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(
    { fillRect: vi.fn() } as unknown as CanvasRenderingContext2D);
  vi.spyOn(png, "canvasPng").mockResolvedValue(new Blob());
  vi.spyOn(png, "preparePng").mockImplementation(async blob => blob);
  const open = vi.spyOn(Api.prototype, "open").mockImplementation(async function (this: Api) {
    this.workshop = workshop;
    return workshop;
  });
  const grant = vi.spyOn(Api.prototype, "grant").mockResolvedValue({});
  vi.spyOn(Api.prototype, "events").mockResolvedValue(new ReadableStream());
  stop = mount(root);
  return { open, grant };
}

async function make() {
  [...root.querySelectorAll("button")].find(b => b.textContent === "Make cards")!.click();
  await vi.waitFor(() => expect(root.textContent).not.toContain("Making cards..."));
}

test("save the workshop before the picture response can be lost", async () => {
  const { grant } = start();
  vi.spyOn(Api.prototype, "putPicture").mockReturnValue(new Promise(() => {}));
  root.querySelectorAll("button")[1]!.click();
  await vi.waitFor(() => expect(Api.prototype.putPicture).toHaveBeenCalledOnce());
  const saved = JSON.parse(sessionStorage.getItem("workshop") ?? "null");
  expect(saved?.workshop?.workshop_id).toBe(workshop.workshop_id);
  expect(saved.state.screen).toBe("upload");
  stop();
  stop = mount(root);
  expect(root.querySelector("canvas")).toBeTruthy();
  expect(grant).not.toHaveBeenCalled();
});

test("retry a lost upload response in the same workshop and grant after conflict", async () => {
  const { open, grant } = start();
  const receipt = vi.spyOn(Api.prototype, "receipt").mockResolvedValue({ state: "picture" });
  vi.mocked(png.canvasPng).mockImplementation(async () => new Blob(["A"]));
  const put = vi.spyOn(Api.prototype, "putPicture")
    .mockRejectedValueOnce(new ApiError(0, "network", "Try again."))
    .mockRejectedValueOnce(new ApiError(409, "wrong_state", "Check the step."));
  await make();
  expect(grant).not.toHaveBeenCalled();
  await make();
  expect(open).toHaveBeenCalledOnce();
  expect(receipt).toHaveBeenCalledOnce();
  expect(put.mock.calls[1]![0]).toBe(put.mock.calls[0]![0]);
  expect(grant).toHaveBeenCalledOnce();
  expect(root.textContent).toContain("Your cards");
});

test("open a fresh workshop for a changed drawing after a lost response", async () => {
  const { open, grant } = start();
  const fresh = { workshop_id: "v".repeat(16), token: crypto.randomUUID() };
  vi.mocked(png.canvasPng).mockResolvedValueOnce(new Blob(["A"])).mockResolvedValue(new Blob(["B"]));
  const put = vi.spyOn(Api.prototype, "putPicture")
    .mockRejectedValueOnce(new ApiError(0, "network", "Try again."))
    .mockResolvedValue({ asset_id: "drawing" });
  await make();
  open.mockImplementationOnce(async function (this: Api) { return this.workshop = fresh; });
  const granted: string[] = [];
  grant.mockImplementation(async function (this: Api) {
    granted.push(this.workshop!.workshop_id);
    return {};
  });
  await make();
  expect(granted).toEqual([fresh.workshop_id]);
  expect(await put.mock.calls[1]![0].text()).toBe("B");
});

test.each([["new", true], ["picture", false]] as const)(
  "reject a picture conflict without proof (state %s, retry %s)", async (state, retry) => {
    const { grant } = start();
    vi.spyOn(Api.prototype, "receipt").mockResolvedValue({ state });
    const put = vi.spyOn(Api.prototype, "putPicture")
      .mockRejectedValue(new ApiError(409, "wrong_state", "Check the step."));
    if (retry) {
      put.mockRejectedValueOnce(new ApiError(0, "network", "Try again."));
      await make();
    }
    await make();
    expect(grant).not.toHaveBeenCalled();
    expect(root.textContent).toContain("Check the step.");
  },
);

test.each([["new", "Draw your face"], ["failed", "Your cards"]])(
  "recover a saved upload when the server reports %s", async (state, title) => {
    sessionStorage.setItem("workshop", JSON.stringify({ workshop, state: advance(initial, "upload") }));
    const { grant } = start();
    grant.mockRejectedValue(new ApiError(409, "wrong_state", "Check the step."));
    vi.spyOn(Api.prototype, "receipt").mockResolvedValue({ state });
    await make();
    expect(root.textContent).toContain(title);
  },
);
