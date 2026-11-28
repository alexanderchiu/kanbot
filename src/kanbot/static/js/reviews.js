import { api } from "./api.js";
import { onChange, poll } from "./live.js";
import { $, el } from "./dom.js";
import { timestamp } from "./format.js";
import { showToast } from "./toast.js";

// Reviews tab: agent branches after their blind review, shown as diffs, with what to do
// next. Branch, diff and review text come from agents, so they only go in as text nodes.
const view = $("reviews-view");
let active = false;
let showDecided = false;
const openDiffs = new Set(); // Review IDs whose diff is expanded, kept across refreshes.

const OUTCOMES = {
  merged: "Merged",
  pull_request: "Pull request opened",
  sent_back: "Sent back",
  discarded: "Discarded",
  superseded: "Superseded by a newer run",
};
const ACTIONS = [
  { action: "merge", label: "Merge", className: "primary", confirm: (r) => `Merge ${r.branch} into ${r.base_branch}?` },
  { action: "pull_request", label: "Open pull request", className: "", confirm: (r) => `Push ${r.branch} to GitHub and open a pull request?` },
  { action: "send_back", label: "Send back", className: "quiet", confirm: (r) => `Send #${r.ticket_id} back for another agent run on ${r.branch}?` },
  { action: "discard", label: "Discard", className: "danger", confirm: (r) => `Delete ${r.branch} and its work?` },
];

function reviewState(review) {
  if (review.outcome) return OUTCOMES[review.outcome] ?? review.outcome;
  if (review.status === "queued") return "Waiting for review";
  if (review.status === "running") return "Reviewing";
  if (review.status === "failed") return "Review failed";
  return review.risk === "high" ? "High risk" : "Low risk";
}

// A unified diff, one line per row, coloured by its first character.
function renderDiff(text) {
  const pre = el("pre", "diff");
  for (const line of text.split("\n")) {
    let kind = "";
    if (line.startsWith("diff --git")) kind = "file";
    else if (line.startsWith("+++") || line.startsWith("---") || line.startsWith("index ")) kind = "meta";
    else if (line.startsWith("@@")) kind = "hunk";
    else if (line.startsWith("+")) kind = "add";
    else if (line.startsWith("-")) kind = "del";
    pre.append(el("span", kind ? `diff-line diff-${kind}` : "diff-line", line || " "));
  }
  return pre;
}

async function loadDiff(review, holder) {
  holder.replaceChildren(el("p", "reviews-note", "Loading the diff…"));
  try {
    const data = await api("GET", `/api/reviews/${review.id}/diff`);
    if (data.gone) {
      holder.replaceChildren(el("p", "reviews-note", `${review.branch} no longer exists.`));
      return;
    }
    const parts = [];
    if (data.log) parts.push(el("pre", "diff-log", data.log));
    if (data.stat) parts.push(el("pre", "diff-stat", data.stat));
    parts.push(renderDiff(data.diff));
    if (data.truncated) parts.push(el("p", "reviews-note", "The diff is cut short here. Read the rest in the worktree."));
    holder.replaceChildren(...parts);
  } catch (error) {
    holder.replaceChildren(el("p", "run-error", error.message));
  }
}

async function decide(review, action) {
  const spec = ACTIONS.find((a) => a.action === action);
  if (spec.confirm && !confirm(spec.confirm(review))) return;
  try {
    await api("POST", `/api/reviews/${review.id}/decision`, { action });
    showToast(`${spec.label}: #${review.ticket_id}`);
    refreshReviews();
  } catch (error) { showToast(error.message); }
}

function reviewCard(review) {
  const card = el("article", "review");
  card.dataset.flagged = review.flagged && !review.outcome ? "yes" : "no";
  card.dataset.risk = review.risk ?? "";
  const head = el("div", "review-head");
  const title = el("a", "review-title", `#${review.ticket_id} ${review.ticket_title}`);
  title.href = "#board";
  title.addEventListener("click", () => { location.hash = "#board"; });
  head.append(
    el("span", "review-state", reviewState(review)),
    title,
    el("code", "run-branch", review.branch ?? ""),
    el("span", "review-meta", `${review.project} · ${review.commits ?? 0} commit${review.commits === 1 ? "" : "s"} · ${timestamp(review.ended_at || review.created_at)}`),
  );
  card.append(head);
  if (review.summary) card.append(el("p", "review-summary", review.summary));
  if (review.error) card.append(el("p", "run-error", review.error));
  if (review.findings.length) {
    const list = el("ul", "review-findings");
    for (const finding of review.findings) {
      const item = el("li");
      item.dataset.severity = finding.severity;
      item.append(el("span", "finding-severity", finding.severity || "note"));
      if (finding.file) item.append(el("code", "finding-file", finding.file));
      item.append(el("span", "finding-issue", finding.issue));
      list.append(item);
    }
    card.append(list);
  }
  if (review.outcome_detail) card.append(el("p", "reviews-note", review.outcome_detail));

  const diff = el("details", "review-diff");
  const holder = el("div");
  diff.append(el("summary", "", "Diff"), holder);
  diff.open = openDiffs.has(review.id);
  if (diff.open) loadDiff(review, holder);
  diff.addEventListener("toggle", () => {
    if (diff.open) { openDiffs.add(review.id); loadDiff(review, holder); } else openDiffs.delete(review.id);
  });
  card.append(diff);

  if (!review.outcome) {
    const actions = el("div", "review-actions");
    const reviewed = ["done", "failed"].includes(review.status);
    for (const spec of ACTIONS) {
      const button = el("button", `button ${spec.className}`, spec.label);
      button.type = "button";
      button.disabled = !reviewed && ["merge", "pull_request"].includes(spec.action);
      button.addEventListener("click", () => decide(review, spec.action));
      actions.append(button);
    }
    card.append(actions);
  }
  return card;
}

function render(reviews) {
  const body = el("div", "reviews-body");
  const bar = el("div", "reviews-bar");
  const waiting = reviews.filter((r) => !r.outcome);
  const flagged = waiting.filter((r) => r.flagged).length;
  bar.append(el("p", "reviews-note",
    `${waiting.length} branch${waiting.length === 1 ? "" : "es"} waiting, ${flagged} flagged high risk.`
    + " An agent reviews each branch first, seeing only its ticket."));
  const toggle = el("label", "toggle");
  const box = el("input");
  box.type = "checkbox";
  box.checked = showDecided;
  box.addEventListener("change", () => { showDecided = box.checked; refreshReviews(); });
  toggle.append(box, " Show decided");
  bar.append(toggle);
  body.append(bar);
  const shown = showDecided ? reviews : waiting;
  if (!shown.length) body.append(el("p", "reviews-empty", "Nothing to review. Run an agent on a ticket from its panel."));
  for (const review of shown) body.append(reviewCard(review));
  view.replaceChildren(body);
}

async function refreshReviews() {
  if (!active || document.hidden) return;
  try {
    render(await api("GET", "/api/reviews"));
    $("banner").hidden = true;
  } catch {
    $("banner").hidden = false;
  }
}

// The count on the tab: flagged branches waiting on the user.
async function refreshBadge() {
  try {
    const reviews = await api("GET", "/api/reviews?open=true");
    const flagged = reviews.filter((r) => r.flagged).length;
    const badge = $("reviews-badge");
    badge.hidden = flagged === 0;
    badge.textContent = String(flagged);
  } catch { /* The banner covers a lost connection. */ }
}

export function showReviews(show) {
  active = show;
  if (show) refreshReviews();
}

onChange(["tickets"], () => { refreshReviews(); refreshBadge(); });
poll(refreshBadge);
document.addEventListener("visibilitychange", () => refreshReviews());
refreshBadge();
