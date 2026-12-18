import { getStroke } from "perfect-freehand";
import { durations as d } from "../base/tokens.gen";
import { watchMotion } from "./motion";
import "./boil-marks.css";

const shapes = {
  snowflake: [
    [[32, 3], [32, 61]], [[6, 17], [58, 47]], [[6, 47], [58, 17]],
    [[23, 9], [32, 20], [41, 9]], [[23, 55], [32, 44], [41, 55]],
    [[6, 28], [20, 25], [16, 12]], [[48, 52], [44, 39], [58, 36]],
    [[6, 36], [20, 39], [16, 52]], [[48, 12], [44, 25], [58, 28]],
  ],
  star: [
    [[31, 3], [34, 23]], [[39, 26], [54, 9]], [[44, 32], [61, 35]],
    [[39, 39], [49, 56]], [[31, 43], [28, 61]], [[24, 39], [8, 51]],
    [[3, 29], [21, 31]], [[13, 7], [26, 24]],
  ],
  swash: [[[2, 40], [10, 34], [29, 29], [48, 28], [62, 31], [36, 34], [17, 41]]],
  arrow: [[[4, 48], [9, 31], [21, 20], [38, 18], [57, 32]], [[48, 12], [60, 34], [36, 38]]],
};
type Kind = keyof typeof shapes;
type Mark = Kind | { kind: Kind; seed?: number; x?: number; y?: number };
const ns = "http://www.w3.org/2000/svg";
let serial = 0;

function variants(kind: Kind, seed: number) {
  function jitter() {
    seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
    return seed / 0x80000000 - 1;
  }
  return Array.from({ length: 3 }, () => shapes[kind].map(line => {
    const points = line.map(point => point.map(n => n + jitter()));
    const outline = getStroke(points, { size: 4, thinning: .25, streamline: .2, last: true });
    return "M" + outline.map(pt => pt.map(n => n.toFixed(2)).join(",")).join("L") + "Z";
  }).join(""));
}

export function boilMarks(svg: SVGSVGElement, marks: readonly Mark[]) {
  const groups = marks.map((mark, i) => {
    const { kind, x = 0, y = 0, seed = i + 1 } = typeof mark === "string" ? { kind: mark } : mark;
    const group = document.createElementNS(ns, "g");
    group.setAttribute("transform", "translate(" + x + " " + y + ")");
    group.setAttribute("aria-hidden", "true");
    const path = document.createElementNS(ns, "path");
    path.classList.add("boil-ink");
    const mask = document.createElementNS(ns, "mask");
    mask.id = "boil-trace-" + ++serial;
    mask.classList.add("boil-trace");
    for (const line of shapes[kind]) {
      const trace = document.createElementNS(ns, "path");
      trace.setAttribute("d", "M" + line.join("L"));
      trace.setAttribute("pathLength", "1");
      mask.append(trace);
    }
    group.append(mask, path);
    svg.append(group);
    return { group, path, frames: variants(kind, seed) };
  });
  let clock: number;
  let observer: IntersectionObserver | undefined;
  function show(index: number) {
    for (const { path, frames } of groups) path.setAttribute("d", frames[index]!);
  }
  function stop() {
    window.clearInterval(clock);
    observer?.disconnect();
    for (const { group, path } of groups) {
      group.classList.remove("waiting", "drawing");
      path.removeAttribute("mask");
    }
  }
  const unwatch = watchMotion(still => {
    stop();
    show(0);
    if (still || !groups.length) return;
    if (typeof IntersectionObserver !== "undefined") {
      observer = new IntersectionObserver(entries => {
        for (const { target, isIntersecting } of entries) {
          if (!isIntersecting || !target.classList.contains("waiting")) continue;
          target.classList.replace("waiting", "drawing");
          observer?.unobserve(target);
        }
      });
    }
    for (const { group, path } of groups) {
      path.setAttribute("mask", "url(#" + group.querySelector("mask")!.id + ")");
      group.classList.add(observer ? "waiting" : "drawing");
      observer?.observe(group);
    }
    const start = performance.now();
    clock = window.setInterval(() => show(Math.floor((performance.now() - start) / d.marksBoil) % 3), d.marksBoil);
  });
  return {
    destroy() {
      unwatch();
      stop();
      for (const { group } of groups) group.remove();
    },
  };
}
