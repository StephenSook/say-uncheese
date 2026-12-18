import { afterEach, expect, test, vi } from "vitest";

const name = "VITE_SAY_UNCHEESE_API_ORIGIN";
afterEach(() => {
  vi.unstubAllEnvs();
  vi.resetModules();
});

test.each([undefined, "https://api.example.org", "https://api.example.org:8443",
  "http://127.0.0.1:8787"])("default API origin for %s", async value => {
  vi.stubEnv(name, value);
  const { Api } = await import("./client");
  const fetch = vi.fn(async (_request: Request) => Response.json({}));
  await new Api(undefined, undefined, fetch).status();
  expect(fetch.mock.calls[0]![0].url).toBe((value ?? location.origin) + "/status.json");
});

test.each([
  "", "api.example.org", "ftp://api.example.org", "http://api.example.org",
  "http://localhost:8888", "http://127.0.0.1", "http://127.0.0.1:65536",
  "https://", "https://a/", "https://a/path", "https://a/..", "https://a?x",
  "https://a?", "https://a#x", "https://a#", "https://user@a", "https://a ",
  "https://a\\path", "https://a:",
])("reject %s before the first request", async value => {
  vi.stubEnv(name, value);
  await expect(import("./client")).rejects.toThrow("API origin");
});
