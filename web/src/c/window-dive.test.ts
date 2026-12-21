import { expect, test, vi } from "vitest";
import { durations as d } from "../base/tokens.gen";
import { media } from "./test-support";
import { playWindowDive, shouldPlayIntro } from "./window-dive";

test("gate direct receipts, repeat visits, opt-out and motion preferences", () => {
  sessionStorage.clear();
  const gate = (path: string, reduce = false) =>
    shouldPlayIntro(new URL(path, "https://example.test"), sessionStorage, reduce);
  expect(gate("/")).toBe(true);
  expect(gate("/?intro=1")).toBe(true);
  for (const path of ["/?intro=0", "/r/abc", "/?receipt", "/?receipt=abc"]) expect(gate(path)).toBe(false);
  expect(gate("/", true)).toBe(false);
  sessionStorage.setItem("su.intro.seen", "");
  expect(gate("/")).toBe(false);
});

test.each(["skip", "Escape", "click", "pagehide", "live", "initial", "timeout", "end", "destroy"])(
  "%s exits once and restores the page", exit => {
    const motion = media(exit === "initial");
    sessionStorage.clear();
    const intro = document.createElement("div"), main = document.createElement("main");
    const target = document.createElement("div"), heading = document.createElement("h1");
    intro.append(target);
    main.append(heading);
    document.body.append(intro, main);
    target.getBoundingClientRect = () => new DOMRect(50, 30, innerWidth / 4, innerHeight / 2);
    history.scrollRestoration = "auto";
    const onDone = vi.fn();
    const remove = vi.spyOn(window, "removeEventListener");
    const dive = playWindowDive({ intro, main, target, heading, onDone });
    if (exit !== "initial") {
      expect(main.hasAttribute("inert")).toBe(true);
      expect(history.scrollRestoration).toBe("manual");
      expect(sessionStorage.getItem("su.intro.seen")).toBeTruthy();
      expect(intro.style.getPropertyValue("--zoom")).toBe("4.24");
    }
    switch (exit) {
      case "skip": dive.skip(); break;
      case "Escape": window.dispatchEvent(new KeyboardEvent("keydown", { key: exit })); break;
      case "click": target.click(); break;
      case "pagehide": window.dispatchEvent(new Event(exit)); break;
      case "live": motion.set(true); break;
      case "destroy": dive.destroy(); break;
      case "timeout":
        vi.advanceTimersByTime(d.introDive + d.introSafety - 1);
        expect(onDone).not.toHaveBeenCalled();
        vi.advanceTimersByTime(1);
        break;
      case "end":
        vi.advanceTimersByTime(d.introPageEntrance - 1);
        expect(main.classList.contains("dive-enter")).toBe(false);
        vi.advanceTimersByTime(1);
        expect(main.classList.contains("dive-enter")).toBe(true);
        intro.dispatchEvent(new Event("animationend"));
    }
    expect(intro.isConnected).toBe(false);
    expect(main.hasAttribute("inert")).toBe(false);
    expect(document.activeElement).toBe(heading);
    expect(history.scrollRestoration).toBe("auto");
    expect(onDone).toHaveBeenCalledOnce();
    dive.skip();
    dive.destroy();
    vi.advanceTimersByTime(1); // jsdom schedules storage and focus events on the next turn.
    if (exit !== "initial") {
      for (const name of ["keydown", "pagehide"]) expect(remove).toHaveBeenCalledWith(name, expect.any(Function));
    }
    expect(onDone).toHaveBeenCalledOnce();
  },
);
