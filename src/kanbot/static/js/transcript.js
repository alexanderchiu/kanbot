import { api } from "./api.js";
import { el } from "./dom.js";
import { showToast } from "./toast.js";

// A run's session as a readable transcript that follows the agent while the run is going,
// and the command that continues the session in a terminal. Transcript text comes from
// agents, so it only ever goes in as text nodes.
const POLL_MS = 2500;
const LABELS = { start: "", text: "Claude", tool: "Tool", output: "", denied: "Refused", error: "", done: "" };
// One view per run, kept while the panel is open so re-rendering the run list doesn't
// close an open transcript or lose its place.
const views = new Map();

function entryNode(entry) {
  const row = el("li", "tx-entry");
  row.dataset.kind = entry.kind;
  if (LABELS[entry.kind]) row.append(el("span", "tx-label", LABELS[entry.kind]));
  row.append(el("span", "tx-text", entry.text));
  return row;
}

async function copy(text) {
  try {
    await navigator.clipboard.writeText(text);
    showToast("Copied");
  } catch {
    showToast("Couldn't copy; select the command instead");
  }
}

function resumeNode(command, active) {
  const box = el("div", "tx-resume");
  const hint = active
    ? "To take over, stop the run, then continue its session in a terminal:"
    : "Continue this session in a terminal:";
  const line = el("div", "tx-resume-line");
  const code = el("code", "", command);
  const button = el("button", "button quiet", "Copy");
  button.type = "button";
  button.addEventListener("click", () => copy(command));
  line.append(code, button);
  box.append(el("p", "tx-hint", hint), line);
  return box;
}

function makeView(run) {
  const view = { run, offset: 0, timer: null, loading: false };
  const node = el("details", "run-log");
  const summary = el("summary", "", "Transcript");
  const list = el("ol", "tx-list");
  const resume = el("div");
  const raw = el("a", "tx-raw", "Raw log");
  raw.href = `/api/runs/${run.id}/log`;
  raw.target = "_blank";
  raw.rel = "noopener";
  node.append(summary, list, resume, raw);
  Object.assign(view, { node, list, resume });

  async function load() {
    if (view.loading) return;
    view.loading = true;
    try {
      const data = await api("GET", `/api/runs/${run.id}/transcript?after=${view.offset}`);
      const fresh = data.offset < view.offset || view.offset === 0;
      if (fresh) list.replaceChildren();
      const atBottom = list.scrollHeight - list.scrollTop - list.clientHeight < 24;
      if (data.entries.length) list.querySelector(".tx-empty")?.remove();
      if (fresh && data.skipped) {
        list.append(el("li", "tx-entry tx-note", `… ${data.skipped} earlier entries`));
      }
      list.append(...data.entries.map(entryNode));
      if (!list.children.length) list.append(el("li", "tx-entry tx-note tx-empty", "Nothing yet."));
      if (fresh || atBottom) list.scrollTop = list.scrollHeight;
      view.offset = data.offset;
      resume.replaceChildren(...(data.resume ? [resumeNode(data.resume, data.active)] : []));
      if (!data.active) stop();
    } catch (error) {
      showToast(error.message);
      stop();
    } finally {
      view.loading = false;
    }
  }

  function stop() {
    clearInterval(view.timer);
    view.timer = null;
  }

  view.refresh = () => {
    if (!node.open) return stop();
    load();
    if (!view.timer && ["queued", "running", "stopping"].includes(view.run.status)) {
      view.timer = setInterval(load, POLL_MS);
    }
  };
  view.stop = stop;
  node.addEventListener("toggle", view.refresh);
  return view;
}

export function transcriptView(run) {
  let view = views.get(run.id);
  if (!view) views.set(run.id, (view = makeView(run)));
  const changed = view.run.status !== run.status;
  view.run = run;
  if (changed && view.node.open) view.refresh();
  return view.node;
}

export function closeTranscripts() {
  for (const view of views.values()) view.stop();
  views.clear();
}
