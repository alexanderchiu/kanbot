import { api } from "./api.js";
import { onChange } from "./live.js";
import { $, el } from "./dom.js";
import { timestamp } from "./format.js";
import { showToast } from "./toast.js";

// Agent runs in the ticket panel: start one, watch it, stop it. Run text comes from agents,
// so it only ever goes in as text nodes.
const ACTIVE = new Set(["queued", "running", "stopping"]);
const LABELS = {
  queued: "Queued",
  running: "Running",
  stopping: "Stopping",
  finished: "Finished",
  failed: "Failed",
  stopped: "Stopped",
};
let ticket = null;

function runRow(run) {
  const row = el("li", "run");
  row.dataset.runStatus = run.status;
  const head = el("div", "run-head");
  head.append(el("span", "run-status", LABELS[run.status] ?? run.status), el("span", "run-id", `Run ${run.id}`));
  if (run.branch) head.append(el("code", "run-branch", run.branch));
  if (run.commits !== null && run.commits !== undefined) {
    head.append(el("span", "run-commits", `${run.commits} commit${run.commits === 1 ? "" : "s"}`));
  }
  const when = run.ended_at || run.started_at || run.created_at;
  head.append(el("span", "run-when", timestamp(when)));
  if (ACTIVE.has(run.status) && run.status !== "stopping") {
    const stop = el("button", "button quiet run-stop", "Stop");
    stop.type = "button";
    stop.addEventListener("click", async () => {
      try {
        await api("PATCH", `/api/runs/${run.id}`, { status: "stopping" });
        loadRuns();
      } catch (error) { showToast(error.message); }
    });
    head.append(stop);
  }
  row.append(head);
  if (run.error) row.append(el("p", "run-error", run.error));
  if (run.summary) row.append(el("p", "run-summary", run.summary));
  if (run.log_path) {
    const log = el("details", "run-log");
    const summary = el("summary", "", "Log");
    const pre = el("pre");
    log.append(summary, pre);
    log.addEventListener("toggle", async () => {
      if (!log.open) return;
      try {
        const data = await api("GET", `/api/runs/${run.id}/log`);
        pre.textContent = (data.truncated ? "…\n" : "") + data.log;
      } catch (error) { pre.textContent = error.message; }
    });
    row.append(log);
  }
  return row;
}

async function loadRuns() {
  if (!ticket) return;
  const id = ticket.id;
  try {
    const [runs, project] = await Promise.all([
      api("GET", `/api/runs?ticket=${id}`),
      ticket.project ? api("GET", `/api/projects/${encodeURIComponent(ticket.project)}`).catch(() => null) : null,
    ]);
    if (ticket?.id !== id) return;
    const button = $("run-agent");
    const going = runs.some((run) => ACTIVE.has(run.status));
    const resolved = ["done", "cancelled"].includes(ticket.status);
    button.disabled = going || resolved || !project?.registered;
    button.title = !project?.registered
      ? "Link this ticket's project to a repository in Projects first"
      : going ? "A run is already going" : resolved ? "The ticket is closed" : "";
    $("runs").replaceChildren(...runs.map(runRow));
  } catch (error) {
    showToast(error.message);
  }
}

export function showRuns(current) {
  ticket = current;
  $("runs-section").hidden = !current;
  $("runs").replaceChildren();
  if (current) loadRuns();
}

$("run-agent").addEventListener("click", async () => {
  if (!ticket) return;
  try {
    await api("POST", `/api/tickets/${ticket.id}/run`, { created_by: "user" });
    showToast("Queued for an agent");
    loadRuns();
  } catch (error) { showToast(error.message); }
});

$("dialog").addEventListener("close", () => { ticket = null; });
onChange(["tickets"], () => loadRuns());
