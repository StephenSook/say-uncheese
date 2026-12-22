import { ApiError, type Api } from "../api/client";
import type { State } from "./flow";

export function approvals(api: Api, dismiss: (request: string, expired?: boolean) => void,
  fail: (error: unknown) => void, helperArt?: (helper: string) => Element) {
  const list = document.createElement("div");
  const groups = new Map<string, { group: HTMLElement; timer: number }>();

  function show(pending: State["pending"] = []) {
    let focus = groups.size === 0;
    for (const [request, { group, timer }] of groups) {
      if (pending.some(p => p.request === request)) continue;
      if (group.contains(document.activeElement)) focus = true;
      window.clearTimeout(timer);
      groups.delete(request);
      group.remove();
    }
    for (const { request, helper, expiresAt } of pending) {
      if (groups.has(request)) continue;
      const group = document.createElement("div");
      group.setAttribute("role", "group");
      const ask = document.createElement("span");
      ask.textContent = helper + " wants to fetch your picture";
      group.setAttribute("aria-label", ask.textContent);
      if (helperArt) ask.prepend(helperArt(helper));
      const allow = document.createElement("button");
      allow.textContent = "Allow";
      const decline = document.createElement("button");
      decline.textContent = "Don't allow";
      // Only approval has a route. Unanswered requests expire on the server.
      decline.onclick = () => dismiss(request);
      group.onkeydown = event => {
        if (event.key === "Escape") decline.click();
      };
      function expire() {
        allow.disabled = decline.disabled = true;
        dismiss(request, true);
      }
      allow.onclick = async () => {
        if (Date.now() >= expiresAt) return expire();
        allow.disabled = decline.disabled = true;
        try {
          await api.approve(request);
        } catch (error) {
          if (!groups.has(request)) return;
          const status = error instanceof ApiError ? error.status : 0;
          if (status === 401 || status === 403) return fail(error);
          if (status === 404 || Date.now() >= expiresAt) return expire();
          if (status !== 409) {
            allow.disabled = decline.disabled = false;
            fail(error);
            return;
          }
        }
        if (groups.has(request)) dismiss(request);
      };
      group.append(ask, allow, decline);
      const timer = window.setTimeout(() => {
        if (!allow.disabled) expire();
      }, expiresAt - Date.now());
      groups.set(request, { group, timer });
      list.append(group);
    }
    if (focus) list.querySelector("button")?.focus();
  }
  return { list, show };
}
