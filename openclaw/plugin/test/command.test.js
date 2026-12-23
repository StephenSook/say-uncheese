import { execFileSync } from "node:child_process";
import { randomUUID } from "node:crypto";
import {
  chmodSync, existsSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import plugin from "../index.js";

vi.mock("openclaw/plugin-sdk/plugin-entry", () => ({ definePluginEntry: entry => entry }));

const accepted = "The workshop accepted your take-back request.";
const conflict = "Take-back is already running or unavailable at this step.";
const ended = "Your workshop session has ended.";
const unavailable = "I could not reach the workshop.";
const denied = "Only the workshop owner can take the picture back.";
const closed = "No workshop is open.";
const pending = "The workshop has not answered yet. Your take-back may still be running.";
const busy = "The workshop is busy. Try again in a minute.";
let dir, paths, session, command, owner, send;

function register(config) {
  plugin.register({
    pluginConfig: config,
    on() {},
    registerCommand(def) { command = def; },
  });
}

function save(changes = {}) {
  writeFileSync(paths.session_file, JSON.stringify({ ...session, ...changes }), { mode: 0o600 });
}

beforeEach(() => {
  dir = mkdtempSync(join(tmpdir(), "command-test-"));
  paths = { state_file: join(dir, "state"), record_file: join(dir, "record"),
    session_file: join(dir, "session") };
  session = { api: "https://workshop.invalid", workshop_id: randomUUID(), token: randomUUID() };
  owner = { senderIsOwner: true, assertOwnerCurrent: vi.fn() };
  send = vi.fn().mockResolvedValue({ status: 200 });
  vi.stubGlobal("fetch", send);
  save();
  command = undefined;
  register(paths);
  expect(command?.name).toBe("takeback");
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  rmSync(dir, { recursive: true, force: true });
});

async function checkReply(ctx, sentence, calls) {
  const reply = await command.handler(ctx);
  expect(JSON.stringify(reply).includes(session.token)).toBe(false);
  expect(JSON.stringify(reply).includes(session.workshop_id)).toBe(false);
  expect(reply).toEqual({ text: sentence });
  expect(send.mock.calls.length).toBe(calls);
  expect(existsSync(paths.record_file)).toBe(false);
}

it.each(["https://workshop.invalid", "http://127.0.0.1:8080", "http://[::1]"])(
  "posts once as the current owner to %s with a deadline", async api => {
    expect(command.acceptsArgs).toBe(false);
    expect(command.requireAuth).toBe(true);
    save({ api });
    const timeout = vi.spyOn(AbortSignal, "timeout");
    await checkReply(owner, accepted, 1);
    expect(owner.assertOwnerCurrent).toHaveBeenCalledOnce();
    expect(owner.assertOwnerCurrent.mock.invocationCallOrder[0]).toBeLessThan(send.mock.invocationCallOrder[0]);
    const [[url, options]] = send.mock.calls;
    expect(String(url) === api + "/v1/workshops/" + session.workshop_id + "/takeback").toBe(true);
    expect(options.method).toBe("POST");
    expect(options.body).toBe("{}");
    expect(options.redirect).toBe("error");
    expect(options.headers["Content-Type"]).toBe("application/json");
    expect(options.headers.Authorization === "Bearer " + session.token).toBe(true);
    expect(timeout).toHaveBeenCalledOnce();
    expect(options.signal).toBe(timeout.mock.results[0].value);
  },
);

it.each([[200, accepted], [409, conflict], [401, ended], [403, ended],
  [503, busy], [500, unavailable], [307, unavailable]])(
  "replies to status %i without following a redirect or reading the body", async (status, reply) => {
    const text = vi.fn(() => session.token + session.workshop_id);
    send.mockResolvedValue({ status, headers: { location: "https://other.invalid" }, text });
    await checkReply(owner, reply, 1);
    expect(text).not.toHaveBeenCalled();
  },
);

it("accepts the worker file with an API-issued owner session", async () => {
  const root = fileURLToPath(new URL("../../../", import.meta.url));
  execFileSync(join(root, ".venv/bin/python"), ["-B", "-c", `
import secrets, sys
from pathlib import Path
from services.api.session import Sessions
from services.broker.openclaw_profile import write_session
wid, token, _ = Sessions(secrets.token_bytes(32)).open_with_expiry(owner=True)
write_session(Path(sys.argv[1]), wid, token)
`, dir], { cwd: root });
  paths.session_file = join(dir, "session.json");
  session = JSON.parse(readFileSync(paths.session_file, "utf8"));
  register(paths);
  await checkReply(owner, accepted, 1);
  const [[url, options]] = send.mock.calls;
  expect(String(url) === "http://127.0.0.1:8080/v1/workshops/" + session.workshop_id + "/takeback").toBe(true);
  expect(options.headers.Authorization === "Bearer " + session.token).toBe(true);
});

it("says a slow take-back may still be running instead of saying the workshop was unreachable", async () => {
  // A real take-back answers after it settles, which took about 83 seconds live.
  send.mockRejectedValue(new DOMException(session.workshop_id + session.token, "TimeoutError"));
  await checkReply(owner, pending, 1);
});

it("lets the outgoing check pass every command reply", async () => {
  const { commandReplies } = await import("../command.js");
  for (const reply of [pending, busy, unavailable, accepted]) expect(commandReplies.has(reply)).toBe(true);
});

it("keeps transport errors private", async () => {
  send.mockRejectedValue(new Error(session.workshop_id + session.token));
  await checkReply(owner, unavailable, 1);
});

it("keeps the accepted status if discarding the body fails", async () => {
  const cancel = vi.fn().mockRejectedValue(new Error(session.token));
  send.mockResolvedValue({ status: 200, body: { cancel } });
  await checkReply(owner, accepted, 1);
  expect(cancel).toHaveBeenCalledOnce();
});

it("keeps private values out of tool records and reasons next to a real session file", () => {
  const hooks = {};
  plugin.register({
    pluginConfig: paths,
    on(name, handler) { hooks[name] = handler; },
    registerCommand() {},
  });
  const picture = "/p/" + randomUUID();
  const params = { message: [picture, session.token, session.workshop_id] };
  writeFileSync(paths.state_file, JSON.stringify({ revision: 1, withdrawn: [picture] }));
  const event = { toolName: "exec", params };
  const decision = hooks.before_tool_call(event);
  expect(decision.block).toBe(true);
  hooks.after_tool_call({ ...event, params: { session }, error: session.token });
  const rows = readFileSync(paths.record_file, "utf8");
  expect(rows.trim().split("\n").length).toBe(2);
  for (const value of params.message) {
    expect((rows + decision.blockReason).includes(value)).toBe(false);
  }
});

it("rejects strangers, unknown senders, missing checks and revoked owners", async () => {
  await checkReply({ ...owner, senderIsOwner: false }, denied, 0);
  await checkReply({}, denied, 0);
  await checkReply({ senderIsOwner: true }, denied, 0);
  await checkReply({ ...owner, assertOwnerCurrent: async () => false }, denied, 0);
  owner.assertOwnerCurrent.mockRejectedValue(new Error(session.token));
  await checkReply(owner, denied, 0);
});

it("does not send arguments", async () => {
  await checkReply({ ...owner, args: session.token }, "Use /takeback without arguments.", 0);
});

it("reports an absent session", async () => {
  rmSync(paths.session_file);
  await checkReply(owner, closed, 0);
  register({ state_file: paths.state_file, record_file: paths.record_file });
  await checkReply(owner, closed, 0);
});

it("refuses an exposed, linked or foreign session", async () => {
  chmodSync(paths.session_file, 0o644);
  await checkReply(owner, unavailable, 0);
  rmSync(paths.session_file);
  const other = join(dir, "other");
  writeFileSync(other, JSON.stringify(session), { mode: 0o600 });
  symlinkSync(other, paths.session_file);
  await checkReply(owner, unavailable, 0);
  rmSync(paths.session_file);
  save();
  vi.spyOn(process, "getuid").mockReturnValue(process.getuid() + 1);
  await checkReply(owner, unavailable, 0);
});

it.each(["http://public.invalid", "http://127.0.0.1.example.invalid", "https://user@host.invalid",
  "http://[::2]", "file:///tmp/workshop", "https://host.invalid/?target=x"])(
  "refuses %s before sending", async api => {
    save({ api });
    await checkReply(owner, unavailable, 0);
  },
);

it("rejects malformed sessions without leaking values", async () => {
  save({ workshop_id: "../other" });
  await checkReply(owner, unavailable, 0);
  save({ token: "" });
  await checkReply(owner, unavailable, 0);
  writeFileSync(paths.session_file, session.token);
  await checkReply(owner, unavailable, 0);
});
