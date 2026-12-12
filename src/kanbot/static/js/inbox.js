import { api } from "./api.js";
import { onChange, poll } from "./live.js";
import { $, appendLinked, el } from "./dom.js";
import { timestamp } from "./format.js";
import { openPanel } from "./panel.js";
import { ticketById } from "./state.js";
import { showToast } from "./toast.js";

// Needs you tab: what's waiting on the user, answered in place. Ticket text comes from
// agents, so it only ever goes in as text nodes.
const view = $("inbox-view");
let active = false;
let shown = null; // The payload on screen, so an unchanged one isn't redrawn mid-typing.
const drafts = new Map(); // Answers being typed, by item key.
let projects = []; // Project tags to choose from.

const KINDS = {
  question: "Question",
  review: "Review",
  failed: "Run failed",
  ci: "CI failing",
  unclear: "Which project?",
  stale: "Still needed?",
};

function button(label, className, onClick) {
  const node = el("button", `button ${className}`, label);
  node.type = "button";
  node.addEventListener("click", async () => {
    node.disabled = true;
    try {
      await onClick();
    } catch (error) {
      showToast(error.message);
    }
    node.disabled = false;
  });
  return node;
}

async function done(message) {
  showToast(message);
  await refreshInbox(true);
}

async function run(item) {
  await api("POST", `/api/tickets/${item.ticket_id}/run`, { created_by: "user" });
  await done(`#${item.ticket_id} queued for an agent`);
}

// web is true or false to allow or refuse the web, when the agent asked for it.
async function send(item, text, andRun, web) {
  if (web === undefined && !text.trim()) return showToast("Type an answer first");
  await api("POST", `/api/tickets/${item.ticket_id}/answer`, { answer: text, run: andRun, web });
  drafts.delete(item.key);
  await done(andRun ? `#${item.ticket_id} answered and queued` : `#${item.ticket_id} answered`);
}

function answerForm(item) {
  const form = el("div", "inbox-answer");
  const box = el("textarea");
  box.rows = 2;
  box.placeholder = "Your answer";
  box.setAttribute("aria-label", `Answer #${item.ticket_id}`);
  box.value = drafts.get(item.key) ?? "";
  box.dataset.key = item.key;
  box.addEventListener("input", () => drafts.set(item.key, box.value));
  const actions = el("div", "inbox-actions");
  if (item.wants_web) {
    box.placeholder = "Anything to add (optional)";
    actions.append(
      button("Allow web access", "primary", () => send(item, box.value, item.can_run, true)),
      button("Carry on without it", "quiet", () => send(item, box.value, item.can_run, false)),
    );
  } else {
    if (item.can_run) actions.append(button("Answer and run", "primary", () => send(item, box.value, true)));
    actions.append(button(item.can_run ? "Answer only" : "Answer", item.can_run ? "quiet" : "primary", () => send(item, box.value, false)));
  }
  form.append(box, actions);
  return form;
}

// A ticket with no project: pick one, and add anything an agent would need to know.
function projectForm(item) {
  const form = el("div", "inbox-answer");
  const select = el("select", "control");
  select.setAttribute("aria-label", `Project for #${item.ticket_id}`);
  select.append(new Option("Choose a project", ""), ...projects.map((name) => new Option(name, name)));
  select.value = drafts.get(`${item.key}:project`) ?? "";
  select.addEventListener("change", () => drafts.set(`${item.key}:project`, select.value));
  const actions = el("div", "inbox-actions");
  actions.append(select, button("Set project", "primary", async () => {
    if (!select.value) return showToast("Choose a project first");
    await api("PATCH", `/api/tickets/${item.ticket_id}`, { project: select.value, actor: "user" });
    await done(`#${item.ticket_id} moved to ${select.value}`);
  }));
  form.append(actions);
  return form;
}

function actionsFor(item) {
  if (item.kind === "question") return answerForm(item);
  if (item.kind === "unclear") return projectForm(item);
  const actions = el("div", "inbox-actions");
  if (item.kind === "review") {
    const link = el("a", "button primary", "Open in Reviews");
    link.href = "#reviews";
    actions.append(link);
  } else if (item.kind === "stale") {
    actions.append(
      button("Keep", "", async () => {
        await api("POST", `/api/tickets/${item.ticket_id}/notes`, { body: "Still wanted.", author: "user" });
        await done(`Keeping #${item.ticket_id}`);
      }),
      button("Cancel ticket", "danger", async () => {
        await api("PATCH", `/api/tickets/${item.ticket_id}`, { status: "cancelled", actor: "user" });
        await done(`#${item.ticket_id} cancelled`);
      }),
    );
    if (item.can_run) actions.append(button("Run with agent", "quiet", () => run(item)));
  } else if (item.can_run) {
    actions.append(button(item.kind === "ci" ? "Fix with agent" : "Run again", "primary", () => run(item)));
  }
  return actions;
}

function card(item) {
  const node = el("article", "inbox-item");
  node.dataset.kind = item.kind;
  const head = el("div", "inbox-head");
  const title = el("button", "inbox-title", `#${item.ticket_id} ${item.title}`);
  title.type = "button";
  title.addEventListener("click", () => {
    const ticket = ticketById(item.ticket_id);
    if (ticket) openPanel(ticket);
  });
  const since = item.kind === "stale" ? `untouched since ${timestamp(item.since)}` : timestamp(item.since);
  head.append(
    el("span", "inbox-kind", item.wants_web ? "Web access?" : KINDS[item.kind] ?? item.kind),
    title,
    el("span", "inbox-meta", [item.project, since].filter(Boolean).join(" · ")),
  );
  node.append(head);
  if (item.text && !["stale", "unclear"].includes(item.kind)) {
    const text = el("p", "inbox-text");
    appendLinked(text, item.text);
    node.append(text);
  }
  node.append(actionsFor(item));
  return node;
}

function section(items, heading, empty) {
  const nodes = [el("h2", "inbox-heading", heading)];
  if (!items.length && empty) nodes.push(el("p", "inbox-empty", empty));
  nodes.push(...items.map(card));
  return nodes;
}

function render(items) {
  const focused = view.contains(document.activeElement) ? document.activeElement.dataset.key : null;
  const caret = focused ? document.activeElement.selectionStart : 0;
  const body = el("div", "inbox-body");
  const waiting = items.filter((i) => i.kind !== "stale");
  const stale = items.filter((i) => i.kind === "stale");
  body.append(...section(waiting, `Waiting on you · ${waiting.length}`, "Nothing is waiting on you."));
  if (stale.length) body.append(...section(stale, `Do we really need these? · ${stale.length}`));
  view.replaceChildren(body);
  if (focused) {
    const box = [...view.querySelectorAll("textarea")].find((t) => t.dataset.key === focused);
    box?.focus();
    box?.setSelectionRange(caret, caret);
  }
}

// Keeps the tab's count current wherever the user is, and the list while it's open.
async function refreshInbox(force = false) {
  if (document.hidden) return;
  try {
    const { items } = await api("GET", "/api/inbox");
    const waiting = items.filter((i) => i.kind !== "stale").length;
    const badge = $("inbox-badge");
    badge.hidden = waiting === 0;
    badge.textContent = String(waiting);
    if (!active) return;
    if (items.some((i) => i.kind === "unclear")) {
      projects = (await api("GET", "/api/projects")).map((p) => p.name);
    }
    const payload = JSON.stringify([items, projects]);
    if (!force && payload === shown) return;
    shown = payload;
    render(items);
    $("banner").hidden = true;
  } catch {
    $("banner").hidden = false;
  }
}

export function showInbox(show) {
  active = show;
  if (show) refreshInbox(true);
}

onChange(["tickets"], () => refreshInbox());
poll(refreshInbox);
document.addEventListener("visibilitychange", () => refreshInbox());
refreshInbox();
