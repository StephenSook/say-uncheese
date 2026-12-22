type Core = {
  memory: WebAssembly.Memory;
  card_alloc(length: number): number;
  card_render(input: number, length: number): number;
  card_check(recipe: number, recipeLength: number, png: number, pngLength: number): number;
  card_free(address: number, length: number): void;
};

async function load() {
  const response = await fetch("/card-core.wasm");
  if (!response.ok) throw new Error("Card renderer unavailable");
  const { instance } = await WebAssembly.instantiate(await response.arrayBuffer());
  return instance.exports as unknown as Core;
}

let modulePromise: Promise<Core> | undefined;

function core() {
  return modulePromise ??= load().catch(error => {
    modulePromise = undefined;
    throw error;
  });
}

function encode(recipe: object) {
  return new TextEncoder().encode(JSON.stringify(recipe));
}

export async function redraw(recipe: object) {
  const wasm = await core();
  const bytes = encode(recipe);
  const input = wasm.card_alloc(bytes.length);
  try {
    new Uint8Array(wasm.memory.buffer, input, bytes.length).set(bytes);
    const output = wasm.card_render(input, bytes.length);
    if (!output) throw new Error("Invalid clean recipe");
    // Rendering can grow memory. Read the header from the new buffer.
    const header = new DataView(wasm.memory.buffer, output, 8);
    const width = header.getUint32(0, true), height = header.getUint32(4, true);
    const length = width * height * 4;
    try {
      const data = new Uint8ClampedArray(wasm.memory.buffer, output + 8, length).slice();
      return { width, height, data };
    } finally {
      wasm.card_free(output, 8 + length);
    }
  } finally {
    wasm.card_free(input, bytes.length);
  }
}

/** 1 the exact clean card file, 0 any other PNG bytes, -1 no verdict. The module makes the clean
 * file itself and compares bytes, so no canvas read (and no browser privacy noise) is involved. */
export async function verifyPng(recipe: object, png: Uint8Array) {
  const wasm = await core();
  const text = encode(recipe);
  const input = wasm.card_alloc(text.length);
  try {
    const card = wasm.card_alloc(png.length);
    try {
      // The second allocation can grow memory. Write both through the current buffer.
      new Uint8Array(wasm.memory.buffer, input, text.length).set(text);
      new Uint8Array(wasm.memory.buffer, card, png.length).set(png);
      return wasm.card_check(input, text.length, card, png.length);
    } finally {
      wasm.card_free(card, png.length);
    }
  } finally {
    wasm.card_free(input, text.length);
  }
}
