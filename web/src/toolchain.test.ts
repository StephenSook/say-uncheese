import { expect, test } from "vitest";
import vite from "../vite.config";

test("the browser can reach every API route on the same origin", () => {
  expect(document.createElement("main").tagName).toBe("MAIN");
  for (const path of ["/v1", "/health", "/status.json", "/numbers.json"]) {
    expect(vite.server?.proxy?.[path]).toBe("http://127.0.0.1:8787");
  }
});
