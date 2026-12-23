import { isIPv4 } from "node:net";
import { readJson } from "./files.js";

const denied = { text: "Only the workshop owner can take the picture back." };
const closed = { text: "No workshop is open." };
const unavailable = { text: "I could not reach the workshop." };
// A take-back answers only after it settles, which can take well over the 30 second wait.
const pending = { text: "The workshop has not answered yet. Your take-back may still be running." };
const busy = { text: "The workshop is busy. Try again in a minute." };

const usage = { text: "Use /takeback without arguments." };
const accepted = { text: "The workshop accepted your take-back request." };
const conflict = { text: "Take-back is already running or unavailable at this step." };
const ended = { text: "Your workshop session has ended." };

export const commandReplies = new Set(
  [denied, closed, unavailable, pending, busy, usage, accepted, conflict, ended].map(reply => reply.text),
);

export function endpoint({ api, workshop_id, token }) {
  if (typeof api !== "string" || typeof workshop_id !== "string" ||
      !/^[A-Za-z0-9_-]{16,64}$/.test(workshop_id) ||
      typeof token !== "string" || !/^[A-Za-z0-9_-]+$/.test(token)) return;
  const url = new URL(api);
  if (url.username || url.password || url.search || url.hash || url.pathname !== "/") return;
  if (url.protocol === "http:") {
    if (url.hostname === "localhost") url.hostname = "127.0.0.1";
    const ipv4 = isIPv4(url.hostname) && url.hostname.startsWith("127.");
    if (!ipv4 && url.hostname !== "[::1]") return;
  } else if (url.protocol !== "https:") {
    return;
  }
  return new URL("/v1/workshops/" + workshop_id + "/takeback", url);
}

async function takeBack(ctx, path) {
  const assertOwnerCurrent = ctx?.assertOwnerCurrent;
  if (ctx?.senderIsOwner !== true || typeof assertOwnerCurrent !== "function") return denied;
  if (ctx.args?.trim()) return usage;
  if (!path) return closed;

  let session, url;
  try {
    session = readJson(path, true);
    url = endpoint(session);
    if (!url) return unavailable;
  } catch (error) {
    return error.code === "ENOENT" ? closed : unavailable;
  }

  try {
    if (await assertOwnerCurrent() === false) return denied;
  } catch {
    return denied;
  }
  try {
    const response = await fetch(url, {
      method: "POST",
      headers: { Authorization: "Bearer " + session.token, "Content-Type": "application/json" },
      body: "{}",
      redirect: "error",
      signal: AbortSignal.timeout(30000),
    });
    try {
      await response.body?.cancel();
    } catch {
      // Discarding the response cannot undo a request the workshop accepted.
    }
    // Acceptance does not establish completion. Only the receipt can do that.
    if (response.status === 200) return accepted;
    if (response.status === 409) {
      return conflict;
    }
    if (response.status === 401 || response.status === 403) {
      return ended;
    }
    if (response.status === 503) return busy;
  } catch (error) {
    // Transport errors may contain the request URL, so only the error name is read.
    if (error?.name === "TimeoutError") return pending;
  }
  return unavailable;
}

export function registerCommand(api, path) {
  api.registerCommand({
    name: "takeback",
    description: "Ask the workshop to take your picture back.",
    acceptsArgs: false,
    requireAuth: true,
    handler: ctx => takeBack(ctx, path),
  });
}
