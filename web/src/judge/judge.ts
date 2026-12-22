import { art } from "../app/art";
import { pillBar } from "../c/pill-bar";
import { createReceipt } from "../c/receipt";
import { words } from "../c/words";
import { run } from "./run.gen";
import "./judge.css";

const repo = "https://github.com/StephenSook/say-uncheese";
const files = repo + "/blob/main/";
const copy = words.judge;

type Transfer = { sent: number; arrived: number; size: number; finished: boolean };
type Run = {
  id: string; build: string; day: string;
  helper: { tool: string; command: string; method: string; path: string };
  push: Transfer; withhold: Transfer;
  elapsedMs: number; captured: number; current: number; message: string;
  loads: {
    hash: string; version?: number; generation?: number; inCut: boolean;
    when: string; sameAsStart: boolean;
  }[];
  event: string; denial: string;
  cutLayer: string; retryLayer: string;
  receipt: Record<"N" | "K" | "F" | "pending" | "unverified" | "S" | "U" | "U_changed" | "U_unknown" | "D", number>;
};

function element<K extends keyof HTMLElementTagNameMap>(tag: K, text?: string) {
  const el = document.createElement(tag);
  if (text !== undefined) el.textContent = text;
  return el;
}

/** A command line that wraps only between words, so a flag like --recipe never splits. */
function commandLine(text: string) {
  const pre = element("pre");
  text.split(" ").forEach((word, i) => {
    if (i) pre.append(" ");
    const span = element("span", word);
    span.className = "word";
    pre.append(span);
  });
  return pre;
}

function link(label: string, href: string) {
  const a = element("a", label);
  a.href = href;
  return a;
}

function section(title: string, ...children: HTMLElement[]) {
  const block = element("section");
  block.append(element("h2", title), ...children);
  return block;
}

function chart(saved: Run) {
  const plot = element("div");
  plot.className = "transfers";
  const size = saved.push.size;
  for (const key of ["push", "withhold"] as const) {
    const { sent, arrived, finished } = saved[key];
    const label = element("label");
    const meter = element("meter");
    meter.min = 0;
    meter.max = size;
    meter.value = sent;
    // Browsers draw their own meter parts at different heights, so the bar draws the fill.
    meter.style.setProperty("--part", 100 * sent / size + "%");
    const amount = sent.toLocaleString("en-US") + " " + copy.bytes + " " + copy.sent + " · " +
      arrived.toLocaleString("en-US") + " " + copy.arrived;
    label.append(element("strong", copy[key]), element("b", finished ? copy.full : copy.short),
      element("span", amount), meter);
    plot.append(label);
  }
  const scale = element("div");
  scale.append(element("span", "0"), element("span", size.toLocaleString("en-US") + " " + copy.bytes));
  plot.append(scale);
  return plot;
}

function stoppedBy(layer: string) {
  const labels: Record<string, string> = copy.layers;
  return element("strong", copy.stoppedBy + " " + labels[layer]);
}

function policyLoads(saved: Run) {
  const list = element("ul");
  const when: Record<string, string> = {
    start: copy.loadStart, before: copy.loadBefore, after: copy.loadAfter,
  };
  for (const load of saved.loads) {
    const parts = [when[load.when]];
    if (load.version !== undefined) parts.push(copy.version + " " + load.version);
    if (load.generation !== undefined) parts.push(copy.generation + " " + load.generation);
    parts.push(load.hash);
    if (load.sameAsStart) parts.push(copy.sameAsStart);
    if (load.inCut) parts.push(copy.inCut);
    list.append(element("li", parts.join(" · ")));
  }
  return list;
}

function commands(folder: string) {
  const text = [
    "git clone " + repo + ".git",
    "cd say-uncheese",
    "python3 -I -B eval/core_scene.py --verify " + folder,
  ].join("\n");
  const pre = element("pre");
  const code = element("code", text);
  pre.append(code);
  const button = element("button", copy.copy);
  button.onclick = async () => {
    try {
      await navigator.clipboard.writeText(text);
      button.textContent = copy.copied;
    } catch {
      window.getSelection()?.selectAllChildren(code);
      button.textContent = copy.select;
    }
  };
  return section(copy.check, pre, button);
}

function results(page: HTMLElement, saved: Run) {
  const folder = "evidence/core-scene/" + saved.id;
  const raw = files + folder + "/";
  function record(title: string, file = "records.json") {
    const a = link(copy.record, raw + file);
    a.ariaLabel = copy.record + ", " + title;
    return a;
  }

  const meta = element("div");
  meta.className = "actions";
  meta.append(link(saved.day + " · " + saved.id, raw + "run.json"),
    link(copy.build + " " + saved.build.slice(0, 8), repo + "/commit/" + saved.build));

  const { tool, command, method, path } = saved.helper;
  const helper = section(copy.helper,
    element("strong", copy.tool + " · " + tool), commandLine(command),
    element("strong", copy.photoRequest), commandLine(method + " " + path),
    record(copy.helper));

  const details = element("p", (saved.elapsedMs / 1000).toFixed(1) + " " + copy.elapsed + " · " +
    copy.policy + " " + saved.captured + " → " + saved.current);
  const links = element("div");
  links.className = "actions";
  links.append(record(copy.stopped), link(copy.pair, raw + "controls.json"));
  const stopped = section(copy.stopped, element("p", copy.cut), element("p", copy.control),
    chart(saved), details, stoppedBy(saved.cutLayer), element("pre", saved.message), element("strong", copy.loads),
    policyLoads(saved), links);
  stopped.id = "stopped";
  // OpenShell closed the connection itself, so there is no web status to show.
  const answer = copy.shell + " " + saved.event;
  const blocked = section(copy.blocked, element("p", copy.request), element("p", answer), stoppedBy(saved.retryLayer),
    element("pre", saved.denial), record(copy.blocked));
  blocked.id = "blocked";

  const proof = section(copy.proof, stopped, blocked);
  page.append(element("p", copy.guide), meta, helper, proof);
  const receipt = createReceipt(proof, { ...saved.receipt, takeback: "complete" });
  const cards = proof.querySelector(".card-receipt")!;
  cards.id = "cards";
  cards.querySelector("h2")!.textContent = copy.cards;
  cards.append(element("p", "Check this card redraws one card without the picture in your browser. " +
    "Pass means the file is the clean card, byte for byte. It does not prove when a card reached a person."),
    record(copy.cards, "receipt.json"));
  const list = element("ul");
  const limitLines = [copy.limitSent, copy.limitLoaded, copy.limitUnproven, copy.limitTested];
  list.append(...limitLines.map(line => element("li", line)));
  const limits = section(copy.limits, list);
  limits.id = "limits";
  proof.append(limits, commands(folder));
  for (const heading of proof.querySelectorAll("section > h2")) heading.ariaLevel = "3";
  return receipt;
}

export function mount(root: HTMLElement, saved: Run | null = run) {
  const page = element("div");
  page.className = "workshop judge";
  const header = element("header");
  header.append(art("wordmark"), words.common.brand);
  page.append(header, element("h1", copy.title));
  const bar = pillBar(header);
  const receipt = saved ? results(page, saved) : undefined;
  if (!saved) page.append(link(copy.check, files + "docs/EVIDENCE.md"));
  const visit = element("footer");
  visit.append(link("Evidence", "/evidence"), element("br"));
  visit.append(link(copy.visit, "/"), element("p", copy.busy));
  page.append(visit);
  root.replaceChildren(page);
  // The sections arrive after the browser first looks for the fragment.
  const target = document.getElementById(location.hash.slice(1));
  if (target?.matches("section") && page.contains(target)) target.scrollIntoView({ behavior: "instant" });
  return () => {
    receipt?.destroy();
    bar.destroy();
  };
}
