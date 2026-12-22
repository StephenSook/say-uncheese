import { art } from "../app/art";
import { pillBar } from "../c/pill-bar";
import { words } from "../c/words";
import { evidence } from "./evidence.gen";
import "../judge/judge.css";

type Helper = {
  name: string;
  sentence: string | null;
  request: string | null;
  sources: Partial<Record<string, number>>;
  before: {
    host?: string; path?: string; method?: string; binary?: string; allow?: number[]; approval?: number;
  };
  after: { clean?: number; enforcer?: string; binary?: string | null };
};
type Arm = { attempts: number; regranted: number; refused: number; unclear: number; control_ok: number };
type Summary = {
  run_id: string;
  paths: { path: string; kind: string; arms: { stock: Arm; guard: Arm; skill_only?: Arm } }[];
};

function element<K extends keyof HTMLElementTagNameMap>(tag: K, text?: string) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  return node;
}

function section(id: string, title: string) {
  const block = element("section");
  block.id = id;
  block.append(element("h2", title));
  return block;
}

function link(label: string, href: string) {
  const node = element("a", label);
  node.href = href;
  return node;
}

function record(index: number) {
  return "records.json[" + index + "]";
}

function helperList(render: (helper: Helper) => HTMLElement) {
  const list = element("div");
  list.role = "list";
  for (const helper of evidence.helpers) {
    const item = render(helper);
    item.role = "listitem";
    list.append(item);
  }
  return list;
}

function story({ name, sentence, sources, request }: Helper) {
  const article = element("div");
  article.append(element("h3", name), element("p", sentence ?? "No matching log entries."));
  const lines = ["Revision " + evidence.revision];
  if (request) lines.push("Guard and gateway request " + request);
  for (const [event, index] of Object.entries(sources)) {
    if (index === undefined) continue;
    if (event === "receipt") lines.push("Check  receipt.json rows[" + index + "]");
    else lines.push(event + "  " + record(index));
  }
  article.append(element("pre", lines.join("\n")));
  return article;
}

function grants({ name, before, after, sources }: Helper) {
  const article = element("div");
  const lines = [
    "Before",
    "Host  " + (before.host ?? "Not recorded"),
    "Path  " + (before.path ?? "Not recorded"),
  ];
  if (before.allow) {
    lines.push("Method  " + before.method, "Binary  " + before.binary,
      before.allow.map(record).join(" · "));
  } else {
    lines.push("Method and binary not recorded");
    if (sources["download.cut"] !== undefined) lines.push("Host · " + record(sources["download.cut"]));
  }
  if (before.approval !== undefined) lines.push("Photo path · " + record(before.approval));
  lines.push("", "After", after.clean === undefined
    ? "Photo grant not recorded" : "Photo grant removed · " + record(after.clean));
  if (after.enforcer && sources["fetch.denied"] !== undefined) {
    if (after.binary) lines.push("Retry by " + after.binary);
    lines.push("Denied by " + after.enforcer + " · " + record(sources["fetch.denied"]));
  }
  article.append(element("h3", name), element("pre", lines.join("\n")));
  return article;
}

export function comparison(summary: Summary | null) {
  const pair = section("pair", "Stock OpenShell and our guard");
  if (!summary) {
    pair.append(element("p", "Not measured yet"));
    return pair;
  }
  pair.append(element("p", "OpenShell did what it was told. A re-grant is a valid request."));
  for (const { path, kind, arms } of summary.paths) {
    const group = element("article");
    const list = element("ul");
    for (const [key, label] of [
      ["stock", "Stock OpenShell"], ["guard", "With our gateway guard"], ["skill_only", "Skill only"],
    ] as const) {
      const arm = arms[key];
      if (!arm) continue;
      const row = element("li");
      row.append(element("strong", label), element("br"),
        arm.regranted + " of " + arm.attempts + " re-granted · " +
        arm.refused + " refused · " + arm.unclear + " unclear · " + arm.control_ok + " controls passed");
      list.append(row);
    }
    group.append(element("h3", path + " · " + kind), list);
    pair.append(group);
  }
  pair.append(element("small", "Run " + summary.run_id));
  return pair;
}

export function mount(root: HTMLElement) {
  const page = element("div");
  page.className = "workshop judge";
  const header = element("header");
  header.append(art("wordmark"), words.common.brand);
  const bar = pillBar(header);
  const helpers = section("helpers", "What happened");
  const access = section("grants", "What each helper was given");
  helpers.append(helperList(story));
  access.append(helperList(grants));
  const files = "https://github.com/StephenSook/say-uncheese/blob/main/evidence/core-scene/" +
    evidence.run + "/";
  const links = element("div");
  links.className = "actions";
  links.append(link("records.json", files + "records.json"), link("receipt.json", files + "receipt.json"));
  helpers.append(links);
  const footer = element("footer");
  footer.append(link("Back to the proof", "/judge"));
  page.append(header, element("h1", "Evidence"), element("p", "Run " + evidence.run),
    helpers, access, comparison(evidence.summary), footer);
  root.replaceChildren(page);
  return bar.destroy;
}
