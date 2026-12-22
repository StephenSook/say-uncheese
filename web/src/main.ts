import "./base/fonts";
import "./base/base.css";
import { mount } from "./app/app";

async function start(root: HTMLElement) {
  if (location.pathname === "/judge" || location.pathname === "/judge/") {
    return (await import("./judge/judge")).mount(root);
  }
  if (location.pathname === "/evidence" || location.pathname === "/evidence/") {
    return (await import("./evidence/evidence")).mount(root);
  }
  if (new URLSearchParams(location.search).get("plain") !== "1") {
    try { return mount(root); }
    catch { /* Use the plain workshop if the drawing screen cannot start. */ }
  }
  return (await import("./plain/app")).mount(root);
}

const close = await start(document.querySelector("main")!);
window.addEventListener("pagehide", close, { once: true });
window.addEventListener("pageshow", event => {
  if (event.persisted) location.reload();
});
