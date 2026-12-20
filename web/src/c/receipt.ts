import type { Api, Receipt } from "../api/client";
import { createCardWall, plainItem, type wallState } from "./card-wall";
import { durations } from "../base/tokens.gen";
import { watchMotion } from "./motion";
import { createStamp } from "./verdict-stamp";
import { words } from "./words";
import "./receipt.css";

const labels = words.receipt;
const count = (n: unknown): n is number => typeof n === "number" && Number.isSafeInteger(n) && n >= 0;

function totals(receipt: Receipt) {
  const { N, K, F, pending, unverified } = receipt;
  // The ledger's own invariant: every replacement is passed, failed, pending or unverified.
  if (!count(N) || !count(K) || !count(F) || !count(pending) || !count(unverified)
    || K + F + pending + unverified !== N) return;
  return { N, K, F, pending, unverified };
}

function counters(panel: HTMLElement, receipt: Receipt, values: ReturnType<typeof totals>) {
  if (!values) {
    const warning = document.createElement("p");
    warning.role = "alert";
    warning.textContent = words.common.guide;
    panel.append(warning);
    return;
  }

  const { N, K, F, pending, unverified } = values;
  const list = document.createElement("dl");
  const numbers: { el: HTMLElement; value: number }[] = [];
  // Zero pending, unverified, changed or unchecked is noise; zero U or D is the proof, so show it.
  const hideZero = new Set(["pending", "unverified", "U_changed", "U_unknown"]);
  for (const key of ["N", "K", "F", "pending", "unverified", "S", "U", "U_changed", "U_unknown", "D"] as const) {
    const value = receipt[key];
    if (!count(value) || (!value && hideZero.has(key))) continue;
    const group = document.createElement("div");
    const label = document.createElement("dt");
    label.textContent = labels[key];
    const el = document.createElement("dd");
    el.setAttribute("aria-label", String(value));
    numbers.push({ el, value });
    group.append(label, el);
    list.append(group);
  }
  const check = document.createElement("small");
  const terms = [K, F, ...[pending, unverified].filter(n => n > 0)];
  check.textContent = [terms.join(` ${labels.plus} `), labels.equals, N].join(" ");
  panel.append(list, check);

  const start = performance.now();
  let frame: number, done = false;
  function roll(still: boolean) {
    if (done) return;
    window.cancelAnimationFrame(frame);
    const elapsed = performance.now() - start;
    done = true;
    numbers.forEach(({ el, value }, i) => {
      const amount = (elapsed - i * durations.counterStagger) / durations.counterRoll;
      const n = still || amount >= 1 ? value : Math.floor(value * Math.max(0, amount));
      el.textContent = String(n);
      if (n !== value) done = false;
    });
    if (!done) frame = window.requestAnimationFrame(() => roll(false));
  }
  const unwatch = watchMotion(roll);
  return () => { unwatch(); window.cancelAnimationFrame(frame); };
}

function verdict(state: unknown) {
  switch (state) {
    case "released": case "sent": case "already_sent": case "already sent": return "sent";
    case "rebuilt": return "rebuilt";
    case "not_rebuilt": case "not_rebuilt_yet": case "not rebuilt": return "not_rebuilt";
    case "unchanged": case "changed": return state;
  }
}

type Helpers = ReturnType<typeof wallState>["helpers"];

function checks(panel: HTMLElement, helpers?: Helpers) {
  if (!helpers?.size) return;
  const block = document.createElement("section");
  block.className = "receipt-checks";
  const heading = document.createElement("h3");
  heading.textContent = labels.checks;
  block.append(heading);
  const results = [...helpers.values()];
  for (const [check, kinds] of [
    ["download", ["cut", "not_cut", "none_open"]],
    ["fetch", ["denied", "not_denied", "unchecked"]],
    ["regrant", ["refused", "allowed", "unchecked"]],
  ] as const) {
    const row = document.createElement("div");
    const label = document.createElement("strong");
    label.textContent = labels[check];
    row.append(label);
    for (const kind of kinds) {
      const n = results.filter(facts => facts.get(check) === kind).length;
      if (!n) continue;
      const { el } = createStamp(kind);
      if (n === 1) row.append(el);
      else {
        const group = document.createElement("span");
        group.setAttribute("role", "img");
        group.setAttribute("aria-label", words.stamp[kind] + ", " + n + " " + labels.helpers);
        group.append(el, " x" + n);
        row.append(group);
      }
    }
    if (row.childElementCount > 1) block.append(row);
  }
  if (block.childElementCount > 1) panel.append(block);
}

export function createReceipt(root: HTMLElement, receipt: Receipt, options: { onRetry?(): void; helpers?: Helpers } = {}) {
  const panel = document.createElement("section");
  panel.className = "card-receipt";
  // Even on a compact receipt, only helper events supply checks.
  const compact = receipt.totals ?? receipt;
  if (!("N" in receipt) && compact && typeof compact === "object" &&
      "rebuilt" in compact && count(compact.rebuilt) &&
      "already_sent" in compact && count(compact.already_sent)) {
    for (const key of ["rebuilt", "already_sent"] as const) {
      const row = document.createElement("p");
      row.textContent = labels[key] + " " + compact[key];
      panel.append(row);
    }
    checks(panel, options.helpers);
    root.append(panel);
    return { destroy() { panel.remove(); } };
  }
  const headline = document.createElement("h2");
  panel.append(headline);
  const retry = document.createElement("button");
  const detail = document.createElement("p");
  const values = totals(receipt);
  const settled = values && values.pending === 0 && values.unverified === 0;
  const reportedDone = receipt.takeback === "complete" || receipt.takeback === "already_taken_back"
    || receipt.takeback === "no_helpers";
  if (receipt.takeback === "no_helpers") detail.textContent = labels.guide;
  switch (!values || (reportedDone && !settled) ? "incomplete" : receipt.takeback) {
    case "complete":
    case "already_taken_back":
    case "no_helpers":
      headline.textContent = words.common.takenBack;
      break;
    case "incomplete":
      headline.textContent = labels.incomplete;
      retry.type = "button";
      retry.textContent = words.common.retry;
      retry.onclick = () => {
        if (options.onRetry) options.onRetry();
        else if (typeof receipt.onRetry === "function") receipt.onRetry();
        else root.dispatchEvent(new Event("retry"));
      };
      panel.append(retry);
      break;
    case "superseded":
      headline.textContent = labels.superseded;
      break;
    default:
      headline.textContent = labels.unknown;
      detail.textContent = String(receipt.takeback ?? "");
  }
  if (detail.textContent) panel.append(detail);
  const stop = counters(panel, receipt, values);
  checks(panel, options.helpers);
  const list = document.createElement("ul");
  const stamps: ReturnType<typeof createStamp>[] = [];
  if (Array.isArray(receipt.cards)) {
    // The wall keeps a replacement in its first card's place, so the receipt does too.
    const replacements = new Set<string>();
    const results = new Map<string, string>();
    const states = new Map(receipt.cards.map(card => [card?.card ?? card?.card_id, card?.state]));
    for (const row of Array.isArray(receipt.rows) ? receipt.rows : []) {
      const id = "c" + row?.replacement_version_id;
      replacements.add(id);
      const status = row?.status;
      const fallback = status === "passed" ? "rebuilt" : status === "failed" ? "not_rebuilt" :
        status === "pending" || status === "unverified" ? status : "unknown";
      results.set("c" + row?.old_version_id, states.get(id) ?? fallback);
    }
    for (const card of receipt.cards) {
      const id = card?.card ?? card?.card_id;
      if (typeof id !== "string" || !id || replacements.has(id)) continue;
      const row = document.createElement("li");
      const item = plainItem(card.template);
      row.textContent = item ? words.wall[item] : words.wall.card + " " + (list.childElementCount + 1);
      const state: unknown = card.state === "failed" ? results.get(id) ?? "failed" : card.state;
      const kind = item && state === "unknown" ? "unchecked" : verdict(state);
      if (kind) {
        const stamp = createStamp(kind);
        row.append(stamp.el);
        stamps.push(stamp);
      } else if (state === "pending" || state === "unverified") row.append(labels[state]);
      else row.append(state === "failed" ? words.wall.not_made : labels.unknown);
      list.append(row);
    }
  }
  if (list.childElementCount) panel.append(list);
  root.append(panel);
  return {
    destroy() {
      stop?.();
      retry.onclick = null;
      for (const stamp of stamps) stamp.destroy();
      panel.remove();
    },
  };
}

// Both retry buttons belong to the same workshop and use the same event cursor.
export function createTakebackWall(root: HTMLElement, api: Api) {
  const wall = createCardWall(root, { onRetry });
  const error = document.createElement("p");
  error.role = "alert";
  let receipt: ReturnType<typeof createReceipt> | undefined;
  let last = 0;
  let active: AbortController | undefined;
  let destroyed = false;

  function apply(event: Parameters<typeof wall.apply>[0]) {
    if (destroyed || !Number.isSafeInteger(event.seq) || event.seq < 1) return;
    last = Math.max(last, event.seq);
    wall.apply(event);
  }

  function show(latest: Receipt) {
    if (destroyed) return;
    const helpers = wall.reconcile(latest);
    receipt?.destroy();
    receipt = createReceipt(root, latest, { onRetry, helpers });
  }

  // The POST publishes its receipt before returning. Drain that attempt,
  // including helper failures outside the generated event name list.
  async function resume(signal: AbortSignal) {
    const body = await api.events(last, signal);
    const reader = body.getReader();
    const decoder = new TextDecoder("utf-8", { fatal: true });
    let buffer = "";
    try {
      while (!signal.aborted) {
        const { done, value } = await reader.read();
        const lines = (buffer + decoder.decode(value, { stream: !done })).split("\n");
        buffer = done ? "" : lines.pop()!;
        for (const line of lines) {
          if (!line.trim()) continue;
          const item = JSON.parse(line);
          if (!Number.isSafeInteger(item?.seq) || item.seq <= 0 || item.seq > last + 1 ||
              typeof item.name !== "string" || typeof item.time !== "string") throw new Error();
          if (item.seq <= last) continue;
          if (!item.data || typeof item.data !== "object" || Array.isArray(item.data) ||
              !Number.isFinite(Date.parse(item.time))) {
            last = item.seq;
            continue;
          }
          apply(item);
          if (item.name === "receipt.ready" && typeof item.data.status === "string") return;
        }
        if (done) throw new Error();
      }
    } finally {
      void reader.cancel().catch(() => {});
    }
  }

  async function onRetry() {
    if (active || destroyed) return;
    const controller = new AbortController();
    active = controller;
    error.remove();
    try {
      const current = await api.receipt();
      if (destroyed) return;
      if (current.state !== "ready" && current.state !== "failed") {
        show(current);
        return;
      }
      await api.takeBack();
      if (destroyed) return;
      await resume(controller.signal);
      if (!destroyed) show(await api.receipt());
    } catch {
      if (!destroyed) {
        error.textContent = words.wall.broken;
        root.append(error);
      }
    } finally {
      active = undefined;
    }
  }

  return {
    apply, show,
    destroy() {
      destroyed = true;
      active?.abort();
      error.remove();
      wall.destroy();
      receipt?.destroy();
    },
  };
}
