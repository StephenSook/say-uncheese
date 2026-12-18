import type { Receipt } from "../api/client";
import { durations } from "../base/tokens.gen";
import { watchMotion } from "./motion";
import { createStamp } from "./verdict-stamp";
import { words } from "./words";
import "./receipt.css";

const labels = words.receipt;
const count = (n: unknown): n is number => typeof n === "number" && Number.isSafeInteger(n) && n >= 0;

// Absent extra totals count as zero; present ones must be counts.
const extra = (n: unknown) => (n === undefined ? 0 : n);

function totals(receipt: Receipt) {
  const { N, K, F } = receipt;
  const pending = extra(receipt.pending), unverified = extra(receipt.unverified);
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
  }
}

export function createReceipt(root: HTMLElement, receipt: Receipt, options: { onRetry?(): void } = {}) {
  const panel = document.createElement("section");
  panel.className = "card-receipt";
  const headline = document.createElement("h2");
  panel.append(headline);
  const retry = document.createElement("button");
  const detail = document.createElement("p");
  const values = totals(receipt);
  const settled = values && values.pending === 0 && values.unverified === 0;
  const reportedDone = receipt.takeback === "complete" || receipt.takeback === "already_taken_back"
    || receipt.takeback === "no_helpers";
  if (receipt.takeback === "no_helpers") detail.textContent = labels.guide;
  switch (reportedDone && !settled ? "incomplete" : receipt.takeback) {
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
  const list = document.createElement("ul");
  const stamps: ReturnType<typeof createStamp>[] = [];
  if (Array.isArray(receipt.cards)) {
    for (const card of receipt.cards) {
      const id = card?.card ?? card?.card_id;
      if (typeof id !== "string" || !id) continue;
      const row = document.createElement("li");
      row.textContent = id;
      const kind = verdict(card.state);
      if (kind) {
        const stamp = createStamp(kind);
        row.append(stamp.el);
        stamps.push(stamp);
      } else row.append(labels.unknown);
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
