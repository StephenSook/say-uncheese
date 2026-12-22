import { deflateSync } from "node:zlib";

const table = Array.from({ length: 256 }, (_, n) => {
  let c = n;
  for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
  return c >>> 0;
});

function crc(bytes: Uint8Array) {
  let c = 0xffffffff;
  for (const b of bytes) c = table[(c ^ b) & 0xff]! ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}

function chunk(type: string, data: Uint8Array) {
  const body = Buffer.concat([Buffer.from(type, "ascii"), data]);
  const out = Buffer.alloc(12 + data.length);
  out.writeUInt32BE(data.length, 0);
  body.copy(out, 4);
  out.writeUInt32BE(crc(body), 8 + data.length);
  return out;
}

/** Test only: an 8-bit RGB PNG of the given RGBA pixels (alpha dropped). */
export function rgbPng({ width, height, data }: { width: number; height: number; data: Uint8ClampedArray }) {
  const stride = width * 3 + 1;
  const rows = Buffer.alloc(stride * height);
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      const from = (y * width + x) * 4, to = y * stride + 1 + x * 3;
      rows[to] = data[from]!;
      rows[to + 1] = data[from + 1]!;
      rows[to + 2] = data[from + 2]!;
    }
  }
  const header = Buffer.alloc(13);
  header.writeUInt32BE(width, 0);
  header.writeUInt32BE(height, 4);
  header.set([8, 2, 0, 0, 0], 8);
  return new Uint8Array(Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    chunk("IHDR", header), chunk("IDAT", deflateSync(rows)), chunk("IEND", new Uint8Array()),
  ]));
}

/** Test only: the clean card file, made by the shipped module the way the server makes it. */
export async function cardFile(recipe: object) {
  const { readFileSync } = await import("node:fs");
  const { instance } = await WebAssembly.instantiate(readFileSync("public/card-core.wasm"));
  const core = instance.exports as unknown as {
    memory: WebAssembly.Memory;
    card_alloc(length: number): number;
    card_png(input: number, length: number): number;
    card_free(address: number, length: number): void;
  };
  const text = new TextEncoder().encode(JSON.stringify(recipe));
  const input = core.card_alloc(text.length);
  new Uint8Array(core.memory.buffer, input, text.length).set(text);
  const output = core.card_png(input, text.length);
  core.card_free(input, text.length);
  if (!output) throw new Error("Invalid clean recipe");
  const size = new DataView(core.memory.buffer, output, 4).getUint32(0, true);
  const png = new Uint8Array(core.memory.buffer.slice(output + 4, output + 4 + size));
  core.card_free(output, 4 + size);
  return png;
}
