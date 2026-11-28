import { api } from "./api.js";
import { onChange, poll } from "./live.js";
import { $, el } from "./dom.js";
import { formatAgo, formatElapsed, timestamp } from "./format.js";
import { openPanel } from "./panel.js";
import { ticketById } from "./state.js";
import { showToast } from "./toast.js";

// Activity tab: is the runner alive, what's running and queued, the scheduler's jobs, and
// recent events. Ticket titles, branches and messages come from agents, so they only go
// in as text nodes.
const view = $("activity-view");
// The runner's heartbeat goes stale quietly, without a change event, so look again often.
const REFRESH_MS = 5000;
let active = false;
let data = null;
let fetchedAt = 0;
let editing = false;
const openHistories = new Set(); // Jobs whose history is expanded, kept across refreshes.

const RUN_LABELS = { queued: "Queued", running: "Running", stopping: "Stopping" };
const REVIEW_LABELS = { queued: "Waiting for review", running: "Reviewing" };
const JOB_TITLES = { checkins: "Check-ins", audit: "Audit", pickup: "Pickup" };

const plural = (n, word, many = `${word}s`) => `${n} ${n === 1 ? word : many}`;

// Seconds since the data was fetched, so elapsed times keep counting between refreshes.
const drift = () => Math.floor((Date.now() - fetchedAt) / 1000);

// Seconds from the board's clock to a timestamp: negative for the past.
function secondsUntil(iso) {
  return Math.round((Date.parse(iso) - Date.parse(data.now)) / 1000) - drift();
}

function liveElapsed(seconds) {
  const node = el("span", "", formatElapsed(seconds + drift()));
  node.dataset.elapsed = String(seconds);
  return node;
}

function tick() {
  if (!active || !data) return;
  for (const node of view.querySelectorAll("[data-elapsed]")) {
    node.textContent = formatElapsed(Number(node.dataset.elapsed) + drift());
  }
  for (const node of view.querySelectorAll("[data-at]")) node.textContent = relative(node.dataset.at);
}

function relative(iso) {
  if (!iso) return "never";
  const seconds = secondsUntil(iso);
  if (seconds > 0) return `in ${formatElapsed(seconds)}`;
  return formatAgo(-seconds);
}

function when(iso) {
  const node = el("span", "", relative(iso));
  if (iso) {
    node.dataset.at = iso;
    node.title = timestamp(iso);
  }
  return node;
}

function ticketLink(id, title) {
  const button = el("button", "act-ticket", title ? `#${id} ${title}` : `#${id}`);
  button.type = "button";
  button.title = `Open #${id}`;
  button.addEventListener("click", () => {
    const ticket = ticketById(id);
    if (ticket) openPanel(ticket);
    else showToast(`Ticket #${id} isn't on the board. Check the filters.`);
  });
  return button;
}

function section(title, count, ...children) {
  const node = el("section", "act-section");
  const head = el("h2", "act-heading", title);
  if (count !== undefined) head.append(" ", el("span", "act-count", String(count)));
  node.append(head, ...children);
  return node;
}

function runnerStrip(runner, runs, reviews) {
  const strip = el("div", "act-runner");
  strip.dataset.alive = runner.alive ? "yes" : "no";
  strip.append(el("strong", "act-runner-state", runner.alive ? "Runner running" : "Runner not running"));
  const meta = el("span", "act-runner-meta");
  if (runner.seen_at) {
    meta.append("last heartbeat ", when(runner.seen_at));
    if (runner.alive && runner.max_agents) meta.append(` · ${plural(runner.max_agents, "agent")} at once`);
  } else {
    meta.append("never seen. Start it with ./install.sh");
  }
  if (!runner.alive && runner.seen_at) meta.append(" · check journalctl --user -u kanbot-runner");
  strip.append(meta);
  const going = runs.filter((r) => r.status !== "queued").length;
  const counts = el("span", "act-runner-counts",
    `${going} running · ${runs.length - going} queued · ${plural(reviews.length, "review")}`);
  strip.append(counts);
  return strip;
}

async function stopRun(run, button) {
  if (!confirm(`Stop run ${run.id} on #${run.ticket_id}?`)) return;
  button.disabled = true;
  try {
    await api("PATCH", `/api/runs/${run.id}`, { status: "stopping" });
    showToast(`Stopping run ${run.id}`);
  } catch (error) { showToast(error.message); }
  refreshActivity();
}

function runRow(run) {
  const row = el("li", "act-run");
  row.dataset.runStatus = run.status;
  const head = el("div", "act-row-head");
  head.append(el("span", "act-status", RUN_LABELS[run.status] ?? run.status), ticketLink(run.ticket_id, run.ticket_title));
  const meta = el("div", "act-meta");
  meta.append(el("span", "act-project", run.project));
  if (run.branch) meta.append(el("code", "run-branch", run.branch));
  const elapsed = el("span", "act-elapsed");
  elapsed.append(run.status === "queued" ? "queued " : "for ", liveElapsed(run.elapsed_seconds ?? 0));
  meta.append(elapsed);
  if (run.waiting) {
    const waiting = el("span", "act-waiting", run.waiting);
    waiting.dataset.starting = run.waiting === "starting" ? "yes" : "no";
    meta.append(waiting);
  }
  if (run.status !== "stopping") {
    const stop = el("button", "button quiet act-stop", "Stop");
    stop.type = "button";
    stop.addEventListener("click", () => stopRun(run, stop));
    head.append(stop);
  }
  row.append(head, meta);
  return row;
}

function reviewRow(review) {
  const row = el("li", "act-run");
  row.dataset.runStatus = review.status === "running" ? "running" : "queued";
  const head = el("div", "act-row-head");
  head.append(el("span", "act-status", REVIEW_LABELS[review.status] ?? review.status), ticketLink(review.ticket_id, review.ticket_title));
  const meta = el("div", "act-meta");
  meta.append(el("span", "act-project", review.project), el("code", "run-branch", review.branch ?? ""));
  const elapsed = el("span", "act-elapsed");
  elapsed.append("for ", liveElapsed(review.elapsed_seconds));
  meta.append(elapsed);
  row.append(head, meta);
  return row;
}

async function patchJob(job, body, done) {
  try {
    await api("PATCH", `/api/jobs/${job.name}`, body);
    if (done) showToast(done);
  } catch (error) { showToast(error.message); }
  editing = false;
  refreshActivity();
}

function resultPill(status) {
  const pill = el("span", "act-result", status === "ok" ? "OK" : status === "error" ? "Error" : "Not run yet");
  pill.dataset.result = status ?? "none";
  return pill;
}

function jobCard(job) {
  const card = el("article", "act-job");
  card.dataset.enabled = job.enabled ? "yes" : "no";
  card.dataset.result = job.last_status ?? "none";
  const head = el("div", "act-job-head");
  head.append(el("h3", "", JOB_TITLES[job.name] ?? job.name));
  const toggle = el("label", "act-toggle");
  const box = el("input", "switch");
  box.type = "checkbox";
  box.checked = job.enabled;
  box.setAttribute("aria-label", `${JOB_TITLES[job.name] ?? job.name} on`);
  box.addEventListener("change", () => patchJob(job, { enabled: box.checked }, `${JOB_TITLES[job.name] ?? job.name} ${box.checked ? "on" : "off"}`));
  toggle.append(job.enabled ? "On" : "Off", box);
  head.append(toggle);
  card.append(head, el("p", "act-job-description", job.description));

  const facts = el("dl", "act-facts");
  const fact = (label, ...value) => {
    const cell = el("div");
    const dd = el("dd");
    dd.append(...value);
    cell.append(el("dt", "", label), dd);
    facts.append(cell);
  };
  const interval = el("input", "control act-interval");
  interval.type = "number";
  interval.min = 1;
  interval.max = 10080;
  interval.value = job.interval_minutes;
  interval.setAttribute("aria-label", "Interval in minutes");
  interval.addEventListener("focus", () => { editing = true; });
  interval.addEventListener("blur", () => { if (Number(interval.value) === job.interval_minutes) { editing = false; } });
  interval.addEventListener("change", () => {
    const minutes = Number(interval.value);
    if (!Number.isInteger(minutes) || minutes < 1) { showToast("The interval is a whole number of minutes."); return; }
    patchJob(job, { interval_minutes: minutes }, `${JOB_TITLES[job.name] ?? job.name}: every ${minutes} min`);
  });
  const every = el("span", "act-every");
  every.append("every ", interval, " min");
  fact("Interval", every);
  fact("Last run", when(job.last_run_at));
  fact("Next run", job.run_requested ? "on the next pass" : job.enabled ? when(job.next_run_at) : "off");
  fact("Result", resultPill(job.last_status));
  card.append(facts);
  if (job.last_message) {
    const message = el("p", "act-job-message", job.last_message);
    card.append(message);
  }
  const actions = el("div", "act-job-actions");
  const run = el("button", "button", job.run_requested ? "Waiting for the runner" : "Run now");
  run.type = "button";
  run.disabled = job.run_requested;
  run.addEventListener("click", () => patchJob(job, { run_now: true }, `${JOB_TITLES[job.name] ?? job.name} runs on the next pass`));
  actions.append(run);
  card.append(actions);
  if (job.history.length) {
    const history = el("details", "act-history");
    history.append(el("summary", "", `Last ${plural(job.history.length, "run")}`));
    const list = el("ol", "act-history-list");
    for (const entry of job.history) {
      const item = el("li");
      item.dataset.result = entry.status;
      const time = el("time", "act-history-time", timestamp(entry.ended_at));
      time.dateTime = entry.ended_at;
      item.append(time, el("span", "act-history-status", entry.status === "ok" ? "OK" : "Error"), el("span", "act-history-message", entry.message || "—"));
      list.append(item);
    }
    history.append(list);
    history.open = openHistories.has(job.name);
    history.addEventListener("toggle", () => {
      if (history.open) openHistories.add(job.name); else openHistories.delete(job.name);
    });
    card.append(history);
  }
  return card;
}

const FEED_KINDS = { run: "Run", review: "Review", job: "Job" };

function feedItem(event) {
  const item = el("li", "act-event");
  item.dataset.kind = event.kind;
  item.dataset.event = event.event;
  const time = el("time", "act-event-time", new Date(event.at).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" }));
  time.dateTime = event.at;
  time.title = timestamp(event.at);
  const body = el("div", "act-event-body");
  body.append(el("span", "act-event-kind", FEED_KINDS[event.kind] ?? event.kind), el("span", "act-event-text", event.text));
  if (event.ticket_id) body.append(ticketLink(event.ticket_id, event.ticket_title));
  item.append(time, body);
  return item;
}

function render() {
  const { runner, runs, reviews, jobs, feed } = data;
  const body = el("div", "activity-body");
  body.append(runnerStrip(runner, runs, reviews));

  const runList = el("ul", "act-list");
  runList.append(...runs.map(runRow));
  body.append(section("Runs", runs.length, runs.length ? runList : el("p", "act-empty", "No runs going or queued. Run an agent from a ticket's panel.")));

  if (reviews.length) {
    const reviewList = el("ul", "act-list");
    reviewList.append(...reviews.map(reviewRow));
    body.append(section("Reviews", reviews.length, reviewList));
  }

  const jobGrid = el("div", "act-jobs");
  jobGrid.append(...jobs.map(jobCard));
  body.append(section("Scheduled jobs", undefined, el("p", "act-note", "kanbot-runner runs these on its own. Pickup only works in projects with Auto pickup on, in Projects."), jobGrid));

  const feedList = el("ol", "act-feed");
  feedList.append(...feed.map(feedItem));
  body.append(section("Recent activity", undefined, feed.length ? feedList : el("p", "act-empty", "Nothing has happened yet.")));
  view.replaceChildren(body);
}

export async function refreshActivity() {
  if (!active || document.hidden) return;
  try {
    const next = await api("GET", "/api/activity");
    $("banner").hidden = true;
    // Don't throw away an interval being typed.
    if (!active || editing) return;
    data = next;
    fetchedAt = Date.now();
    render();
  } catch {
    $("banner").hidden = false;
  }
}

export function showActivity(show) {
  active = show;
  editing = false;
  if (show) refreshActivity();
}

onChange(["tickets", "activity"], () => refreshActivity());
poll(() => refreshActivity());
setInterval(() => { if (active) refreshActivity(); }, REFRESH_MS);
setInterval(tick, 1000);
document.addEventListener("visibilitychange", () => refreshActivity());
