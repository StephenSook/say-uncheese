import { createHash } from "node:crypto";
import {
  chmodSync, linkSync, mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { registerHooks } from "../hooks.js";

const owner = "98765432101234567890";
const ctx = { channelId: "telegram", accountId: "default", conversationId: owner };
let root, config, hooks, card, event;
function state(revision, withdrawn) {
  writeFileSync(config.state_file, JSON.stringify({ revision, withdrawn }), { mode: 0o600 });
}

beforeEach(() => {
  root = mkdtempSync(join(tmpdir(), "owner-test-"));
  config = {
    owner_id: owner, session_salt: "a".repeat(64),
    record_file: join(root, "tool-calls.jsonl"), state_file: join(root, "withdrawn.json"),
    session_file: join(root, "session.json"),
  };
  hooks = {};
  registerHooks({ on(name, handler) { hooks[name] = handler; } }, config);
  state(0, []);
  writeFileSync(config.session_file, JSON.stringify({
    token: "test", api: "http://127.0.0.1:8080", workshop_id: "x".repeat(16),
  }), { mode: 0o600 });
  // OpenClaw keeps only its managed outbound media folder when the read tool is denied.
  mkdirSync(join(root, "media", "outbound"), { recursive: true });
  card = join(root, "media", "outbound", "first.png");
  writeFileSync(card, "test card", { mode: 0o600 });
  event = { to: owner, content: "Here is your card.",
    metadata: { channel: "telegram", accountId: "default", mediaUrls: [card] } };
});

afterEach(() => rmSync(root, { recursive: true, force: true }));

function cancelled(reason, message = event, context = ctx) {
  expect(hooks.message_sending(message, context)).toEqual({ cancel: true, cancelReason: reason });
}

it("allows only the first card for this owner, including a local file URL", () => {
  hooks.gateway_start();
  expect(readFileSync(join(root, "ready"), "utf8")).toBe("ready");
  expect(hooks.message_sending(event, ctx)).toBeUndefined();
  event.metadata.mediaUrls = [pathToFileURL(card).href];
  expect(hooks.message_sending(event, ctx)).toBeUndefined();
  cancelled("wrong_target", { ...event, to: "123" });
  cancelled("wrong_target", event, { ...ctx, channelId: "other" });
  cancelled("wrong_target", event, { ...ctx, accountId: "other" });
  writeFileSync(join(root, "media", "first.png"), "test card", { mode: 0o600 });
  for (const urls of [[], [card, card], ["https://invalid.test/first.png"],
    [card + ".other"], [join(root, "first.png")], [join(root, "media", "first.png")],
    [config.session_file]]) {
    event.metadata.mediaUrls = urls;
    cancelled("invalid_media");
  }
  event.metadata.mediaUrls = [card];
  rmSync(card);
  symlinkSync(config.session_file, card);
  cancelled("invalid_media");
});

it.each(["caption", "permissions", "hard link"])("rejects invalid media with bad %s", defect => {
  hooks.gateway_start();
  expect(hooks.message_sending(event, ctx)).toBeUndefined();
  if (defect === "caption") event.content = "Another card.";
  if (defect === "permissions") chmodSync(card, 0o640);
  if (defect === "hard link") linkSync(card, join(root, "copy.png"));
  cancelled("invalid_media");
});

it("rechecks withdrawal, supersession and session closure at dispatch", () => {
  hooks.gateway_start();
  state(2, ["picture"]);
  cancelled("withdrawn");
  expect(JSON.parse(readFileSync(join(root, "cancel.json"), "utf8"))).toEqual("withdrawn");
  state(3, []);
  cancelled("superseded");
  state(0, []);
  expect(hooks.message_sending(event, ctx)).toBeUndefined();
  chmodSync(config.session_file, 0o644);
  cancelled("unavailable");
  rmSync(config.session_file);
  cancelled("superseded");
});

it("returns a cancellation even if a getter or state read throws", () => {
  hooks.gateway_start();
  cancelled("unavailable", { get to() { throw Error(owner); } });
  writeFileSync(config.state_file, "invalid");
  cancelled("unavailable");
  rmSync(root, { recursive: true });
  cancelled("unavailable");
});

it("handles Telegram replies without changing other channels", () => {
  const reply = { text: "Use /takeback to take your picture back." };
  expect(hooks.before_agent_reply({}, ctx)).toEqual({ handled: true, reply });
  expect(hooks.before_agent_reply({}, { channelId: "web" })).toBeUndefined();
  expect(hooks.message_sending({ content: reply.text, to: owner }, ctx)).toBeUndefined();
  expect(hooks.message_sending({ content: "No workshop is open.", to: owner }, ctx)).toBeUndefined();
  cancelled("invalid_media", { content: "other", to: owner });
});

it("salts both session joins, drops the raw chat ID and changes the hash per workshop", () => {
  const sessionKey = "agent:main:telegram:direct:" + owner;
  const call = { toolName: "exec", toolCallId: owner, params: { target: owner } };
  hooks.before_tool_call(call, { sessionKey });
  hooks.after_tool_call(call, { sessionKey });
  config.session_salt = "b".repeat(64);
  hooks.before_tool_call(call, { sessionKey });
  delete config.session_salt;
  hooks.before_tool_call(call, { sessionKey });
  const raw = readFileSync(config.record_file, "utf8");
  expect(raw).not.toContain(owner);
  const ids = raw.trim().split("\n").map(line => JSON.parse(line).session_key);
  const hash = salt => createHash("sha256").update(salt.repeat(64)).update(sessionKey).digest("hex");
  expect(ids).toEqual([hash("a"), hash("a"), hash("b"), null]);
});

it("blocks a direct CLI fallback and contradictory conversation targets", () => {
  cancelled("unavailable");
  hooks.gateway_start();
  cancelled("wrong_target", event, { ...ctx, conversationId: "333" });
  cancelled("wrong_target", { ...event, threadId: "1234" });
});

it("refuses a malformed private session even when it has a token", () => {
  hooks.gateway_start();
  writeFileSync(config.session_file, JSON.stringify({ token: "test", api: "bad" }));
  cancelled("unavailable");
});

it("registers no send or chat hooks in a helper profile without an owner", () => {
  // Helpers deny messaging; a send hook there would cancel their own replies.
  const helper = {};
  const { owner_id: _, ...plain } = config;
  registerHooks({ on(name, handler) { helper[name] = handler; } }, plain);
  expect(Object.keys(helper).sort()).toEqual(["after_tool_call", "before_tool_call"]);
});
