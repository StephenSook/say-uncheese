import { ApiError } from "./client";

const signature = [137, 80, 78, 71, 13, 10, 26, 10];
const optional = new Set(["sRGB", "gAMA", "pHYs"]);

function reject(reason: string): never {
  throw new ApiError(400, reason, "Send a PNG drawing without extra data.");
}

function crc32(bytes: Uint8Array) {
  let crc = -1;
  for (const byte of bytes) {
    crc ^= byte;
    for (let i = 0; i < 8; i++) crc = (crc >>> 1) ^ ((crc & 1) ? 0xedb88320 : 0);
  }
  return ~crc >>> 0;
}

// Match the number of filtered bytes in services/api/images.py, including Adam7 passes.
function rowSizes(header: DataView) {
  if (header.byteLength !== 13) reject("ihdr");
  const w = header.getUint32(0), h = header.getUint32(4);
  if (!w || !h || w > 2048 || h > 2048) reject("dimensions");
  const depth = header.getUint8(8), color = header.getUint8(9), interlace = header.getUint8(12);
  const channels = [1, 0, 3, 1, 2, 0, 4][color];
  const depths = color === 0 ? [1, 2, 4, 8, 16] : color === 3 ? [1, 2, 4, 8] : [8, 16];
  if (!channels || !depths.includes(depth) || header.getUint16(10) || interlace > 1) reject("ihdr");
  const passes: [number, number, number, number][] = interlace ? [
    [0, 0, 8, 8], [4, 0, 8, 8], [0, 4, 4, 8], [2, 0, 4, 4],
    [0, 2, 2, 4], [1, 0, 2, 2], [0, 1, 1, 2],
  ] : [[0, 0, 1, 1]];
  const rows: number[] = [];
  for (const [x, y, dx, dy] of passes) {
    if (x >= w) continue;
    const width = Math.ceil((w - x) / dx);
    for (let i = y; i < h; i += dy) rows.push(1 + Math.ceil(width * channels * depth / 8));
  }
  return rows;
}

async function checkPixels(parts: Blob[], rows: number[]) {
  const reader = new Blob(parts).stream().pipeThrough(new DecompressionStream("deflate")).getReader();
  let row = 0, offset = 0;
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      let pos = 0;
      while (pos < value.length) {
        const size = rows[row];
        if (!size) reject("inflate");
        if (!offset && value[pos]! > 4) reject("decode");
        const count = Math.min(size - offset, value.length - pos);
        offset += count;
        pos += count;
        if (offset === size) { row++; offset = 0; }
      }
    }
    if (row !== rows.length) reject("deflate");
  } catch (error) {
    await reader.cancel().catch(() => {});
    if (error instanceof ApiError) throw error;
    reject("deflate");
  }
}

export function canvasPng(canvas: HTMLCanvasElement): Promise<Blob> {
  return new Promise((resolve, fail) => canvas.toBlob(blob => {
    if (blob) resolve(blob);
    else fail(new ApiError(400, "decode", "Send a PNG drawing without extra data."));
  }, "image/png"));
}

async function reencode(blob: Blob) {
  const bitmap = await createImageBitmap(blob);
  try {
    const canvas = document.createElement("canvas");
    canvas.width = bitmap.width;
    canvas.height = bitmap.height;
    canvas.getContext("2d")!.drawImage(bitmap, 0, 0);
    return await canvasPng(canvas);
  } finally {
    bitmap.close();
  }
}

export async function preparePng(blob: Blob, encode = reencode): Promise<Blob> {
  return inspect(blob, encode);
}

async function inspect(blob: Blob, encode?: typeof reencode): Promise<Blob> {
  if (blob.size > 2097152) throw new ApiError(413, "Content-Length", "Send at most 2097152 bytes.");
  const bytes = new Uint8Array(await blob.arrayBuffer());
  if (!signature.every((b, i) => b === bytes[i])) reject("signature");
  const view = new DataView(bytes.buffer);
  const kept = [blob.slice(0, 8)], pixels: Blob[] = [];
  let rows: number[] | undefined;
  let extra = false, chunks = 0;
  for (let pos = 8; pos < bytes.length;) {
    if (++chunks > 256) reject("too_many_chunks");
    if (pos + 12 > bytes.length) reject("truncated");
    const length = view.getUint32(pos), end = pos + length + 12;
    if (end > bytes.length) reject("truncated");
    const name = String.fromCharCode(...bytes.subarray(pos + 4, pos + 8));
    if (crc32(bytes.subarray(pos + 4, end - 4)) !== view.getUint32(end - 4)) reject("crc");
    if (name === "IHDR") {
      if (rows) reject("duplicate_ihdr");
      rows = rowSizes(new DataView(bytes.buffer, pos + 8, length));
      extra = bytes[pos + 17] === 3; // Indexed pixels need a palette.
    } else if (!rows) reject("ihdr");
    else if (name === "IDAT") {
      if (!length) reject("empty_idat");
      pixels.push(blob.slice(pos + 8, end - 4));
    } else if (name === "IEND") {
      if (length) reject("iend");
      if (end !== bytes.length) {
        reject(String.fromCharCode(...bytes.subarray(end + 4, end + 8)) === "IEND" ? "duplicate_iend" : "trailing");
      }
      if (!pixels.length) reject("idat");
      await checkPixels(pixels, rows);
      if (extra) {
        if (!encode) reject("chunk");
        const fresh = await encode(blob).catch(() => reject("decode"));
        return inspect(fresh);
      }
      // The server rejects even browser metadata. Keep the original image bytes.
      return new Blob([...kept, blob.slice(pos)], { type: "image/png" });
    } else if (!optional.has(name)) extra = true;
    if (!optional.has(name)) kept.push(blob.slice(pos, end));
    pos = end;
  }
  reject("missing_iend");
}
