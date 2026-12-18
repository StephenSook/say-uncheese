import "./base/fonts";
import "./base/base.css";
import { mount } from "./plain/app";

const close = mount(document.querySelector("main")!);
window.addEventListener("pagehide", close, { once: true });
window.addEventListener("pageshow", event => {
  if (event.persisted) location.reload();
});
