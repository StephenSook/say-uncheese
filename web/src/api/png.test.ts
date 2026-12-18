// @vitest-environment node
import { crc32, deflateSync } from "node:zlib";
import { expect, test, vi } from "vitest";
import { preparePng } from "./png";

function word(n: number) {
  const b = Buffer.alloc(4);
  b.writeUInt32BE(n);
  return b;
}

function chunk(name: string, data = Buffer.alloc(0)) {
  const bytes = Buffer.concat([Buffer.from(name), data]);
  return Buffer.concat([word(data.length), bytes, word(crc32(bytes))]);
}

const sig = Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]);
const header = (w = 1) => chunk("IHDR", Buffer.concat([word(w), word(1), Buffer.from([8, 2, 0, 0, 0])]));
const image = (n = 4) => chunk("IDAT", Buffer.from(deflateSync(Buffer.alloc(n))));
const end = chunk("IEND");
const png = (...parts: Buffer[]) => new Blob([new Uint8Array(Buffer.concat([sig, ...parts]))]);
const clean = png(header(), image(), end);

test("remove optional browser chunks before the API sees them", async () => {
  const blob = png(header(), chunk("sRGB", Buffer.alloc(1)), chunk("gAMA", word(45455)),
    chunk("pHYs", Buffer.alloc(9)), image(), end);
  expect(await (await preparePng(blob)).arrayBuffer()).toEqual(await clean.arrayBuffer());
});

test("re-encode unexpected chunks once and inspect the new drawing", async () => {
  const extra = png(header(), chunk("tEXt"), image(), end);
  const encode = vi.fn(async () => clean);
  await preparePng(extra, encode);
  expect(encode).toHaveBeenCalledOnce();
  await expect(preparePng(extra, async () => extra)).rejects.toMatchObject({ error: "chunk" });
});

const corrupt = image();
corrupt[8] = 0;
test.each([
  ["signature", new Blob(["bad"])],
  ["crc", png(header(), corrupt, end)],
  ["dimensions", png(header(2049), image(), end)],
  ["truncated", png(header(), end.subarray(0, 6))],
  ["trailing", png(header(), image(), end, Buffer.alloc(1))],
  ["empty_idat", png(header(), chunk("IDAT"), end)],
  ["inflate", png(header(), image(5), end)],
  ["deflate", png(header(), image(3), end)],
  ["too_many_chunks", png(header(), ...Array(255).fill(image()), end)],
] as const)("reject %s with the API message", async (error, blob) => {
  await expect(preparePng(blob)).rejects.toMatchObject({
    status: 400, error, fix: "Send a PNG drawing without extra data.",
  });
});

test("refuse oversized input before decoding", async () => {
  await expect(preparePng(new Blob([new Uint8Array(2097153)])))
    .rejects.toMatchObject({ status: 413, error: "Content-Length", fix: "Send at most 2097152 bytes." });
});
