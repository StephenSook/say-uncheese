import type { Receipt } from "../api/client";
import { createStamp } from "../c/verdict-stamp";
import type { Result } from "./check";

/** Keep the verdict with the version whose download the visitor opened. */
export function checkControl(card: string, receipt: () => Promise<Receipt>,
  bytes: (card: string) => Promise<Blob> | undefined) {
  const control = document.createElement("div");
  control.className = "card-stamps";
  control.dataset.version = card;
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = "Check this card";
  const result = document.createElement("span");
  result.role = "status";
  button.onclick = async () => {
    button.disabled = true;
    result.replaceChildren();
    let verdict: Result = "Could not check";
    try {
      const [module, room, blob] = await Promise.all([import("./check"), receipt(), bytes(card)]);
      if (blob) verdict = await module.checkCard(room.clean_recipes?.[card], blob);
    } catch {
      // A missing module, receipt or download leaves the check inconclusive.
    }
    result.append(createStamp(verdict, true).el);
    button.disabled = false;
  };
  control.append(button, result);
  return control;
}
