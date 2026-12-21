// The worker has Node. Read only the approved recipe from stdin and return RGBA.
import { readFileSync } from "node:fs";

const wasm = readFileSync(new URL("../../web/public/card-core.wasm", import.meta.url));
const { instance } = await WebAssembly.instantiate(wasm);
const core = instance.exports;
const recipe = readFileSync(0);
const input = core.card_alloc(recipe.length);
new Uint8Array(core.memory.buffer, input, recipe.length).set(recipe);
const output = core.card_render(input, recipe.length);
core.card_free(input, recipe.length);
if (!output) throw new Error("Invalid clean recipe");
const header = new DataView(core.memory.buffer, output, 8);
const size = 8 + 4 * header.getUint32(0, true) * header.getUint32(4, true);
process.stdout.write(Buffer.from(core.memory.buffer, output, size), () => core.card_free(output, size));
