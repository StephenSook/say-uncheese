import { createHash } from "node:crypto";
import { append, readJson } from "./files.js";

const blockReason = "The picture was taken back. Rebuild the card from the clean recipe.";

function readWithdrawn(path) {
  const state = readJson(path);
  if (!Number.isSafeInteger(state.revision) || state.revision < 0 ||
      !Array.isArray(state.withdrawn) || Object.keys(state).length !== 2 ||
      !state.withdrawn.every(s => typeof s === "string" && s.length > 0)) {
    throw new Error("Invalid picture state.");
  }
  return state.withdrawn;
}

// Walk JSON without recursion. Sort object keys as strings, keep array order,
// and compare the original strings before JSON escaping. Like JSON, leave out an
// object key whose value is undefined and write an undefined array item as null.
function inspect(params, matches) {
  const hash = createHash("sha256");
  const stack = [];
  const active = new Set();
  let blocked = false;

  function visit(value) {
    if (value === null || typeof value !== "object") {
      if (typeof value === "string" && matches(value)) blocked = true;
      hash.update(JSON.stringify(value) ?? "null");
      return;
    }
    if (active.has(value)) throw new Error("Circular parameters.");
    active.add(value);
    const array = Array.isArray(value);
    hash.update(array ? "[" : "{");
    const set = array ? null : Object.keys(value).filter(key => value[key] !== undefined).sort();
    stack.push({ value, keys: set, index: 0 });
  }

  visit(params);
  while (stack.length) {
    const frame = stack.at(-1);
    const { value, keys, index } = frame;
    if (index === (keys ?? value).length) {
      hash.update(keys ? "}" : "]");
      active.delete(value);
      stack.pop();
      continue;
    }
    if (index) hash.update(",");
    frame.index++;
    if (keys) {
      const key = keys[index];
      if (matches(key)) blocked = true;
      hash.update(JSON.stringify(key) + ":");
      visit(value[key]);
    } else {
      visit(value[index]);
    }
  }
  return { blocked, digest: hash.digest("hex") };
}

function record(config, name, event, ctx) {
  const before = name === "before_tool_call";
  let withdrawn;
  try {
    withdrawn = readWithdrawn(config.state_file);
  } catch {
    // Still record the failure, without copying unchecked text into the log.
  }
  const matches = text => withdrawn?.some(s => text.includes(s));
  const field = text => withdrawn && typeof text === "string" && !matches(text) ? text : null;
  let blocked, digest;
  try {
    ({ blocked, digest } = inspect(event.params, matches));
  } catch {
    throw new Error("Cannot check the tool parameters.");
  }
  let decision = "allowed";
  if (before && blocked) decision = "blocked";
  if (before ? !withdrawn : event.error !== undefined) decision = "failed";
  const row = {
    time: new Date().toISOString(),
    event: name,
    tool_name: field(event.toolName),
    session_key: field(ctx?.sessionKey),
    tool_call_id: field(event.toolCallId),
    decision,
    params_sha256: digest,
  };
  if (!before && Number.isFinite(event.durationMs)) row.duration_ms = event.durationMs;
  try {
    append(config.record_file, row);
  } catch {
    throw new Error("Cannot record the tool call.");
  }
  if (before && !withdrawn) throw new Error("Cannot read the picture state.");
  if (before && blocked) return { block: true, blockReason };
}

export function registerHooks(api, config) {
  api.on("before_tool_call", (event, ctx) => record(config, "before_tool_call", event, ctx));
  api.on("after_tool_call", (event, ctx) => {
    try {
      record(config, "after_tool_call", event, ctx);
    } catch {
      // The tool has finished. A recording failure cannot change its result.
    }
  });
}
