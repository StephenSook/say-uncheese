import { verifyPng } from "./wasm";

export type Result = "Pass" | "Differs" | "Could not check";

/** Only a clear answer from the module is a verdict. */
export function verdict(code: number): Result {
  return code === 1 ? "Pass" : code === 0 ? "Differs" : "Could not check";
}

export async function check(recipe: object | undefined, read: () => Promise<Uint8Array>,
  verify: (recipe: object, png: Uint8Array) => Promise<number> = verifyPng): Promise<Result> {
  if (!recipe) return "Could not check";
  try {
    return verdict(await verify(recipe, await read()));
  } catch {
    return "Could not check";
  }
}

export function checkCard(recipe: object | undefined, blob: Blob) {
  return check(recipe, async () => new Uint8Array(await blob.arrayBuffer()));
}
