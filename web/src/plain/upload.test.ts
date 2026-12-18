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
  vi.useRealTimers();
});

function start() {
  vi.useFakeTimers();
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(
    { fillRect: vi.fn() } as unknown as CanvasRenderingContext2D);
  vi.spyOn(png, "canvasPng").mockResolvedValue(new Blob());
  vi.spyOn(png, "preparePng").mockResolvedValue(new Blob());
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
  await vi.advanceTimersByTimeAsync(1);
}

test("save the workshop before the picture response can be lost", async () => {
  const { grant } = start();
  vi.spyOn(Api.prototype, "putPicture").mockReturnValue(new Promise(() => {}));
  await make();
  expect(Api.prototype.putPicture).toHaveBeenCalledOnce();
  const saved = JSON.parse(sessionStorage.getItem("workshop") ?? "null");
  expect(saved?.workshop?.workshop_id).toBe(workshop.workshop_id);
  expect(saved.state.screen).toBe("upload");
  expect(grant).not.toHaveBeenCalled();
});

test("retry a lost upload response in the same workshop and grant after conflict", async () => {
  const { open, grant } = start();
  vi.spyOn(Api.prototype, "putPicture")
    .mockRejectedValueOnce(new ApiError(0, "network", "Try again."))
    .mockRejectedValueOnce(new ApiError(409, "wrong_state", "Check the step."));
  await make();
  expect(grant).not.toHaveBeenCalled();
  await make();
  expect(open).toHaveBeenCalledOnce();
  expect(grant).toHaveBeenCalledOnce();
  expect(root.textContent).toContain("Your cards");
});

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
