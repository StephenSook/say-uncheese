import { words } from "./words";
import { durations } from "../base/tokens.gen";
import { watchMotion } from "./motion";
import "./postmark-loader.css";

type Options = {
  items: readonly { url: string; decode(bytes: Uint8Array): Promise<unknown> }[];
  onReady(): void;
  onSkip(): void;
  fetchImpl?: typeof fetch;
  now?: () => number;
  stallMs?: number;
};

export function createPostmarkLoader(root: HTMLElement, {
  items, onReady, onSkip, fetchImpl = fetch, now = () => performance.now(),
  stallMs = durations.loaderStall,
}: Options) {
  const panel = document.createElement("div");
  panel.className = "postmark-loader";
  panel.innerHTML = `<strong role="progressbar" aria-label="${words.loader.loading}" aria-valuemin="0"
    aria-valuemax="100" aria-valuenow="0">0</strong><span role="status">${words.loader.loading}</span>
    <button type="button" hidden>${words.common.retry}</button><button type="button">${words.loader.skip}</button>`;
  const bar = panel.querySelector("strong")!;
  const status = panel.querySelector("span")!;
  const again = panel.querySelector("button")!;
  const skip = panel.lastElementChild as HTMLButtonElement;
  const unwatch = watchMotion(still => bar.classList.toggle("still", still));
  root.append(panel);

  const jobs = items.map(item => ({ ...item, fraction: 0, usable: false }));
  let attempt: AbortController | undefined;
  let timer: number;
  let ended = false;
  function render() {
    const ready = jobs.every(job => job.usable);
    const total = jobs.reduce((sum, job) => sum + job.fraction, 0);
    const n = ready ? 100 : Math.min(99, Math.floor(total * 100 / jobs.length));
    bar.textContent = String(n);
    bar.setAttribute("aria-valuenow", String(n));
    bar.style.opacity = String(.62 + .38 * n / 100);
    if (ready && !ended) {
      stop();
      status.textContent = words.loader.ready;
      again.hidden = true;
      onReady();
    }
  }

  function stalled() {
    window.clearTimeout(timer);
    status.textContent = words.loader.guide;
    again.hidden = false;
  }
  async function load(job: typeof jobs[number], signal: AbortSignal) {
    try {
      const response = await fetchImpl(job.url, { signal });
      if (signal.aborted) return;
      if (!response.ok || !response.body) throw Error();
      const length = Number(response.headers.get("Content-Length"));
      const reader = response.body.getReader();
      const cancel = () => { void reader.cancel().catch(() => {}); };
      signal.addEventListener("abort", cancel);
      const chunks: Uint8Array[] = [];
      let size = 0;
      try {
        for (;;) {
          const { value, done } = await reader.read();
          if (signal.aborted) return;
          if (done) break;
          chunks.push(value);
          size += value.length;
          if (length > 0) {
            job.fraction = Math.min(1, size / length);
            render();
          }
        }
      } finally {
        signal.removeEventListener("abort", cancel);
        reader.releaseLock();
      }
      if (!(length > 0)) job.fraction = 1;
      render();
      const bytes = new Uint8Array(size);
      let offset = 0;
      for (const chunk of chunks) {
        bytes.set(chunk, offset);
        offset += chunk.length;
      }
      await job.decode(bytes);
      if (signal.aborted) return;
      job.usable = true;
      render();
    } catch {
      if (!signal.aborted) stalled();
    }
  }

  function retry() {
    if (ended) return;
    attempt?.abort();
    window.clearTimeout(timer);
    const { signal } = attempt = new AbortController();
    status.textContent = words.loader.loading;
    again.hidden = true;
    const deadline = now() + stallMs;
    for (const job of jobs) {
      if (job.usable) continue;
      job.fraction = 0;
      void load(job, signal);
    }
    timer = window.setTimeout(stalled, Math.max(0, deadline - now()));
    render();
  }
  function stop() {
    ended = true;
    window.clearTimeout(timer);
    attempt?.abort();
    again.onclick = skip.onclick = null;
    unwatch();
  }
  again.onclick = retry;
  skip.onclick = () => { stop(); onSkip(); };
  return {
    start() { if (!attempt) retry(); },
    retry,
    destroy() { stop(); panel.remove(); },
  };
}
