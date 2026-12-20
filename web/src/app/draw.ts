import { boilMarks } from "../c/boil-marks";
import { drawCanvas } from "../c/draw-canvas";
import { snowButton } from "../c/snow-button";
import { words } from "../c/words";
import { art } from "./art";

export function drawing(heading: HTMLElement, panel: HTMLElement, make: () => void) {
  heading.textContent = words.draw.label;
  const scene = document.createElement("div");
  scene.className = "studio";
  const pad = document.createElement("div");
  pad.className = "pad";
  const pen = drawCanvas(pad);
  const submit = document.createElement("button");
  submit.type = "button";
  submit.textContent = words.draw.make;
  submit.onclick = make;
  const snow = snowButton(submit);
  const actions = document.createElement("div");
  actions.className = "actions";
  actions.append(pen.clear, submit);
  const sketch = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  sketch.setAttribute("viewBox", "0 0 340 225");
  sketch.setAttribute("aria-hidden", "true");
  const marks = boilMarks(sketch, [
    { kind: "star", x: 18, y: 45 }, { kind: "snowflake", x: 248, y: 118 },
    { kind: "arrow", x: 272, y: 0 },
  ]);
  scene.append(art("helper"), art("table"), sketch);
  panel.append(scene, pad, pen.hint, actions);
  return {
    exportPng: pen.exportPng,
    destroy() {
      submit.onclick = null;
      snow.destroy();
      marks.destroy();
      pen.destroy();
    },
  };
}
