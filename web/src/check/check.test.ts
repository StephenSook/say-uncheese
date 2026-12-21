import { expect, test, vi } from "vitest";
import { check, verdict } from "./check";

test("only a clear 1 or 0 from the module is a verdict", () => {
  expect(verdict(1)).toBe("Pass");
  expect(verdict(0)).toBe("Differs");
  for (const code of [-1, 2, NaN, 0.5]) expect(verdict(code)).toBe("Could not check");
});

test("absent recipe, failed read and failed module have no verdict", async () => {
  const png = new Uint8Array([1, 2, 3]);
  const fail = async (): Promise<never> => { throw new Error("unavailable"); };
  const read = vi.fn(async () => png);
  const verify = vi.fn(async () => 1);
  expect(await check(undefined, read, verify)).toBe("Could not check");
  expect(read).not.toHaveBeenCalled();
  expect(await check({}, fail, verify)).toBe("Could not check");
  expect(await check({}, read, fail)).toBe("Could not check");
  expect(await check({ template: "foil-v1" }, read, verify)).toBe("Pass");
  expect(verify).toHaveBeenLastCalledWith({ template: "foil-v1" }, png);
});
