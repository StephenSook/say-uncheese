import { createHash } from "node:crypto";
import { chmodSync, mkdtempSync, readFileSync, rmSync, statSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

// Only the host supplies this SDK. Exercise the actual registration closure.
vi.mock("openclaw/plugin-sdk/plugin-entry", () => ({ definePluginEntry: entry => entry }));

const picture = "/pictures/retired.png";
const params = { z: [{ b: "private value", a: 7 }], "2": null, "10": true };
const event = { toolName: "exec", toolCallId: "call-a", params };
const ctx = { sessionKey: "agent:main:sample" };
const reason = "The picture was taken back. This job is over. Run nothing else.";
let dir, config, plugin, before, after;

function json(path) {
  return JSON.parse(readFileSync(path, "utf8"));
}

function state(withdrawn) {
  writeFileSync(config.state_file, JSON.stringify({ revision: 1, withdrawn }));
}

function records() {
  const text = readFileSync(config.record_file, "utf8");
  expect(text.endsWith("\n")).toBe(true);
  expect(text).not.toContain(picture);
  expect(text).not.toContain("private value");
  return text.trimEnd().split("\n").map(line => JSON.parse(line));
}

beforeEach(async () => {
  dir = mkdtempSync(join(tmpdir(), "tool-test-"));
  config = { session_salt: "a".repeat(64), state_file: join(dir, "state"), record_file: join(dir, "record") };
  plugin = (await import("../index.js")).default;
  const hooks = {};
  const on = (name, handler, options) => {
    expect(options?.matcher).toBeUndefined();
    hooks[name] = handler;
  };
  expect(plugin.register({ pluginConfig: config, on, registerCommand() {} })).toBeUndefined();
  before = hooks.before_tool_call;
  after = hooks.after_tool_call;
});

afterEach(() => rmSync(dir, { recursive: true, force: true }));

it("treats an unset parameter the way JSON does", () => {
  // The host passes a tool's optional parameters as undefined. Refusing those
  // would stop every ordinary call that leaves one out.
  state([picture]);
  expect(before({ ...event, params: { command: "ls", workdir: undefined, list: [undefined] } }, ctx))
    .toBeUndefined();
  expect(before({ ...event, params: { command: "ls", list: [null] } }, ctx)).toBeUndefined();
  const [unset, plain] = records();
  expect(unset.decision).toBe("allowed");
  expect(unset.params_sha256).toBe(plain.params_sha256);
  expect(before({ ...event, params: { workdir: undefined, command: "cat " + picture } }, ctx))
    .toEqual({ block: true, blockReason: reason });
});

it("loads a strict manifest and accepts only distinct absolute paths", () => {
  const pkg = json(new URL("../package.json", import.meta.url));
  expect(pkg.openclaw.extensions).toEqual(["./index.js"]);
  expect(pkg.type).toBe("module");
  const manifest = json(new URL("../openclaw.plugin.json", import.meta.url));
  expect(manifest.id).toBe("say-uncheese");
  expect(plugin.id).toBe(manifest.id);
  expect(manifest.activation.onStartup).toBe(true);
  const schema = manifest.configSchema;
  expect(schema.additionalProperties).toBe(false);
  expect(schema.required.sort()).toEqual(["record_file", "state_file"]);
  expect(Object.keys(schema.properties).sort()).toEqual([
    "owner_id", "record_file", "session_file", "session_salt", "state_file",
  ]);
  for (const [key, property] of Object.entries(schema.properties)) {
    expect(property.type).toBe("string");
    if (key === "session_salt" || key === "owner_id") {
      expect("bad").not.toMatch(new RegExp(property.pattern));
      continue;
    }
    expect("relative").not.toMatch(new RegExp(property.pattern));
    expect("/host/state").toMatch(new RegExp(property.pattern));
    const api = { on() {}, registerCommand() {} };
    for (const path of ["relative", null, "/bad\0path"]) {
      expect(() => plugin.register({ ...api, pluginConfig: { ...config, [key]: path } })).toThrow();
    }
  }
  expect(() => plugin.register({
    on() {}, registerCommand() {}, pluginConfig: { ...config, session_file: config.record_file },
  })).toThrow();
});

it("reads the latest state and matches nested strings, including keys, on any tool", () => {
  const call = { toolName: "other", params: { args: [null, [{ command: "show " + picture }]] } };
  state([]);
  expect(before(call)).toBeUndefined();
  state([picture]);
  expect(before(call)).toEqual({ block: true, blockReason: reason });
  expect(before({ ...event, params: { [picture]: 1 } })).toEqual({ block: true, blockReason: reason });
  expect(before({ ...event, params: { path: "/pictures/retired2.png" } })).toBeUndefined();
  expect(records().map(row => row.decision)).toEqual(["allowed", "blocked", "blocked", "allowed"]);
});

it("handles deeply nested parameters", () => {
  state([picture]);
  let value = picture;
  for (let i = 0; i < 15000; i++) value = [value];
  expect(before({ ...event, params: { value } })).toEqual({ block: true, blockReason: reason });
  expect(records()).toHaveLength(1);
});

it("records canonical hashes, join fields and outcomes, never tool input or output", () => {
  state([picture]);
  before(event, ctx);
  after({ ...event, result: picture, durationMs: 0 }, ctx);
  after({ ...event, error: "private value", durationMs: 12 });
  const digest = createHash("sha256")
    .update('{"10":true,"2":null,"z":[{"a":7,"b":"private value"}]}').digest("hex");
  const base = {
    time: expect.any(String), event: "before_tool_call", tool_name: "exec",
    session_key: createHash("sha256").update(config.session_salt).update(ctx.sessionKey).digest("hex"), tool_call_id: event.toolCallId,
    decision: "allowed", params_sha256: digest,
  };
  const rows = records();
  expect(rows).toEqual([
    base,
    { ...base, event: "after_tool_call", duration_ms: 0 },
    { ...base, event: "after_tool_call", duration_ms: 12, decision: "failed", session_key: null },
  ]);
  expect(new Date(rows[0].time).toISOString()).toBe(rows[0].time);
  expect(statSync(config.record_file).mode & 0o777).toBe(0o600);
});

it("omits withdrawn strings even when they appear in join fields", () => {
  state([picture]);
  const call = { ...event, toolCallId: picture };
  before(call, { sessionKey: picture });
  after(call, { sessionKey: picture });
  expect(records()).toHaveLength(2);
});

it.each([
  ["missing", undefined], ["broken", picture], ["oversized", " ".repeat(1024 ** 2) + '{"revision":0,"withdrawn":[]}'],
  ["negative", '{"revision":-1,"withdrawn":[]}'], ["wrong type", '{"revision":true,"withdrawn":[]}'],
  ["not a list", '{"revision":0,"withdrawn":{}}'], ["empty id", '{"revision":0,"withdrawn":[""]}'],
  ["not a string", '{"revision":0,"withdrawn":[1]}'],
])("throws a fixed error and records a failed decision for %s state", (_, data) => {
  if (data !== undefined) writeFileSync(config.state_file, data);
  expect(() => before(event, ctx)).toThrow(/^Cannot read the picture state\.$/);
  expect(records().map(row => row.decision)).toEqual(["failed"]);
});

it("stops before an unrecorded call and leaves a finished call alone", () => {
  state([]);
  writeFileSync(config.record_file, "");
  chmodSync(config.record_file, 0o644);
  expect(() => before(event)).toThrow(/^Cannot record the tool call\.$/);
  expect(after(event)).toBeUndefined();
  expect(readFileSync(config.record_file, "utf8")).toBe("");
  rmSync(config.record_file);
  rmSync(dir, { recursive: true });
  expect(() => before(event)).toThrow(/^Cannot record the tool call\.$/);
  expect(after(event)).toBeUndefined();
});
