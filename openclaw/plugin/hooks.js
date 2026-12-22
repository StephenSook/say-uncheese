import { createHash } from "node:crypto";
import { lstatSync, realpathSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { pathToFileURL } from "node:url";
import { commandReplies, endpoint } from "./command.js";
import { append, readJson } from "./files.js";

const blockReason = "The picture was taken back. This job is over. Run nothing else.";

function readState(path, privateFile = false) {
  const state = readJson(path, privateFile);
  if (!Number.isSafeInteger(state.revision) || state.revision < 0 ||
      !Array.isArray(state.withdrawn) || Object.keys(state).length !== 2 ||
      !state.withdrawn.every(s => typeof s === "string" && s.length > 0)) {
    throw new Error("Invalid picture state.");
  }
  return state;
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
    withdrawn = readState(config.state_file).withdrawn;
  } catch {
    // Still record the failure, without copying unchecked text into the log.
  }
  const matches = text => withdrawn?.some(s => text.includes(s));
  const field = text => withdrawn && typeof text === "string" && !matches(text) &&
    !(config.owner_id && text.includes(config.owner_id)) ? text : null;
  const session = ctx?.sessionKey;
  const salted = withdrawn && typeof session === "string" && !matches(session) &&
    /^[a-f0-9]{64}$/.test(config.session_salt)
    ? createHash("sha256").update(config.session_salt).update(session).digest("hex") : null;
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
    session_key: salted,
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

const guidance = "Use /takeback to take your picture back.";
const privateWrite = { mode: 0o600, flag: "wx" };

function refusal(config, event, ctx, running) {
  const target = event.to;
  const owner = config.owner_id;
  const meta = event.metadata;
  if (typeof owner !== "string" || !/^[0-9]{1,20}$/.test(owner) ||
      (target !== owner && target !== "telegram:" + owner) || ctx.channelId !== "telegram" ||
      (ctx.accountId !== undefined && ctx.accountId !== "default") ||
      (meta && (meta.channel !== "telegram" ||
        (meta.accountId !== undefined && meta.accountId !== "default")))) return "wrong_target";

  // OpenClaw also projects text replies through this hook. Only our fixed lines may pass.
  const urls = meta?.mediaUrls;
  if (urls === undefined || (Array.isArray(urls) && !urls.length)) {
    if (event.content === guidance || commandReplies.has(event.content)) return;
    return "invalid_media";
  }
  if (!running) return "unavailable";
  if (ctx.conversationId !== target || event.threadId !== undefined) return "wrong_target";
  // With the read tool denied, OpenClaw 2026.12.14 sends local media only from its
  // managed folder <config dir>/media/outbound.
  const card = join(dirname(config.record_file), "media", "outbound", "first.png");
  if (!Array.isArray(urls) || urls.length !== 1 ||
      (urls[0] !== card && urls[0] !== pathToFileURL(card).href) ||
      event.content !== "Here is your card.") return "invalid_media";
  const file = lstatSync(card);
  if (!file.isFile() || file.nlink !== 1 || file.uid !== process.getuid() ||
      (file.mode & 0o7777) !== 0o600 || !file.size ||
      realpathSync(card) !==
        join(realpathSync(dirname(config.record_file)), "media", "outbound", "first.png")) {
    return "invalid_media";
  }

  // One picture, one original card. A newer revision invalidates this pending send.
  const state = readState(config.state_file, true);
  if (state.withdrawn.length) return "withdrawn";
  if (state.revision !== 0) return "superseded";
  try {
    const session = readJson(config.session_file, true);
    if (!endpoint(session)) return "unavailable";
  } catch (error) {
    // The worker closes the session before committing a take-back.
    return error.code === "ENOENT" ? "superseded" : "unavailable";
  }
}

function checkSend(config, event, ctx, running) {
  // OpenClaw sends unchanged on a thrown exception. Even diagnostics must not escape.
  let cancelReason = "unavailable";
  try {
    cancelReason = refusal(config, event, ctx, running);
    if (!cancelReason) return;
  } catch {
    cancelReason = "unavailable";
  }
  try {
    if (config.owner_id && event.content === "Here is your card.") {
      // The CLI may omit hookEffect. Keep only our own fixed reason.
      writeFileSync(join(dirname(config.record_file), "cancel.json"),
        JSON.stringify(cancelReason), privateWrite);
    }
  } catch {
    // A failed record must still cancel the send.
  }
  return { cancel: true, cancelReason };
}

export function registerHooks(api, config) {
  // Owner gateway profile only. Helper profiles deny messaging, and a send hook there
  // would also see their own projected replies.
  if (config.owner_id) {
    // The CLI can fall back to a direct send. Only the gateway may send the card.
    let running = false;
    api.on("message_sending", (event, ctx) => checkSend(config, event, ctx, running));
    api.on("gateway_start", () => {
      writeFileSync(join(dirname(config.record_file), "ready"), "ready", privateWrite);
      running = true;
    });
    api.on("before_agent_reply", (event, ctx) => {
      if ((ctx?.channelId ?? ctx?.channel ?? event?.channelId ?? event?.channel) === "telegram") {
        return { handled: true, reply: { text: guidance } };
      }
    });
  }
  api.on("before_tool_call", (event, ctx) => record(config, "before_tool_call", event, ctx));
  api.on("after_tool_call", (event, ctx) => {
    try {
      record(config, "after_tool_call", event, ctx);
    } catch {
      // The tool has finished. A recording failure cannot change its result.
    }
  });
}
