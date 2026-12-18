import { ApiError, type Api } from "../api/client";
import type { State } from "./flow";

export function approvals(api: Api, dismiss: (request: string) => void, fail: (error: unknown) => void) {
  const list = document.createElement("div");
  const groups = new Map<string, HTMLElement>();

  function show(pending: State["pending"] = []) {
    let focus = groups.size === 0;
    for (const [request, group] of groups) {
      if (pending.some(p => p.request === request)) continue;
      if (group.contains(document.activeElement)) focus = true;
      groups.delete(request);
      group.remove();
    }
    for (const { request, helper } of pending) {
      if (groups.has(request)) continue;
      const group = document.createElement("div");
      group.setAttribute("role", "group");
      group.textContent = helper + " wants to fetch your picture";
      group.setAttribute("aria-label", group.textContent);
      const allow = document.createElement("button");
      allow.textContent = "Allow";
      const decline = document.createElement("button");
      decline.textContent = "Don't allow";
      // Only approval has a route. Unanswered requests expire on the server.
      decline.onclick = () => dismiss(request);
      group.onkeydown = event => {
        if (event.key === "Escape") decline.click();
      };
      allow.onclick = async () => {
        allow.disabled = decline.disabled = true;
        try {
          await api.approve(request);
        } catch (error) {
          if (!groups.has(request)) return;
          if (!(error instanceof ApiError && [404, 409].includes(error.status))) {
            allow.disabled = decline.disabled = false;
            fail(error);
            return;
          }
        }
        if (groups.has(request)) dismiss(request);
      };
      group.append(allow, decline);
      groups.set(request, group);
      list.append(group);
    }
    if (focus) list.querySelector("button")?.focus();
  }
  return { list, show };
}
