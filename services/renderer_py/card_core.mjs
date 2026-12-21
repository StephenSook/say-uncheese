// The worker has Node. Read only the approved recipe from stdin and write the clean card file:
// the exact PNG bytes the visitor's browser makes to check it.
import { readFileSync } from "node:fs";

const wasm = readFileSync(new URL("../../web/public/card-core.wasm", import.meta.url));
const { instance } = await WebAssembly.instantiate(wasm);
const core = instance.exports;
const recipe = readFileSync(0);
const input = core.card_alloc(recipe.length);
new Uint8Array(core.memory.buffer, input, recipe.length).set(recipe);
const output = core.card_png(input, recipe.length);
core.card_free(input, recipe.length);
if (!output) throw new Error("Invalid clean recipe");
const size = 4 + new DataView(core.memory.buffer, output, 4).getUint32(0, true);
const png = Buffer.from(core.memory.buffer.slice(output + 4, output + size));
core.card_free(output, size);
process.stdout.write(png);
