import { watchMotion } from "./motion";
import "./pill-bar.css";

export function pillBar(bar: HTMLElement, scroller: Window | HTMLElement = window) {
  const update = () => {
    const y = "scrollY" in scroller ? scroller.scrollY : scroller.scrollTop;
    bar.classList.toggle("is-pill", y > 24);
  };
  bar.classList.add("pill-bar");
  const unwatch = watchMotion(still => bar.classList.toggle("still", still));
  scroller.addEventListener("scroll", update, { passive: true });
  update();
  return {
    destroy() {
      unwatch();
      scroller.removeEventListener("scroll", update);
      bar.classList.remove("pill-bar", "is-pill", "still");
    },
  };
}
