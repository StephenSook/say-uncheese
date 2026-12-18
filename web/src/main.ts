import "./base/fonts";
import "./base/base.css";
import { mount } from "./app/app";
import { mount as plain } from "./plain/app";

function start(root: HTMLElement) {
  if (new URLSearchParams(location.search).get("plain") === "1") return plain(root);
  try { return mount(root); }
  catch { return plain(root); }
}

const close = start(document.querySelector("main")!);
window.addEventListener("pagehide", close, { once: true });
window.addEventListener("pageshow", event => {
  if (event.persisted) location.reload();
});
