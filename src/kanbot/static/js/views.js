import { $, board } from "./dom.js";
import { showActivity } from "./activity.js";
import { showDebug } from "./debug.js";
import { showInbox } from "./inbox.js";
import { showAgents } from "./agents.js";
import { showProjects } from "./projects.js";
import { showReviews } from "./reviews.js";
import { showStats } from "./stats.js";
import { showWiki } from "./wiki.js";

// The header switch: the hash picks the board, Needs you, Stats, Agents, Reviews, Activity, Wiki,
// Projects or Debug.
const VIEWS = { "#inbox": "inbox", "#stats": "stats", "#agents": "agents", "#reviews": "reviews", "#activity": "activity", "#wiki": "wiki", "#projects": "projects", "#debug": "debug" };

export const currentView = () => VIEWS[location.hash] ?? "board";

export function applyView() {
  const view = currentView();
  document.body.dataset.view = view;
  board.hidden = view !== "board";
  $("inbox-view").hidden = view !== "inbox";
  $("stats-view").hidden = view !== "stats";
  $("agents-view").hidden = view !== "agents";
  $("projects-view").hidden = view !== "projects";
  $("reviews-view").hidden = view !== "reviews";
  $("wiki-view").hidden = view !== "wiki";
  $("activity-view").hidden = view !== "activity";
  $("debug-view").hidden = view !== "debug";
  for (const name of ["board", "inbox", "stats", "agents", "reviews", "activity", "wiki", "projects", "debug"]) {
    const link = $(`view-${name}`);
    if (name === view) link.setAttribute("aria-current", "page"); else link.removeAttribute("aria-current");
  }
  showInbox(view === "inbox");
  showStats(view === "stats");
  showAgents(view === "agents");
  showProjects(view === "projects");
  showReviews(view === "reviews");
  showWiki(view === "wiki");
  showActivity(view === "activity");
  showDebug(view === "debug");
}

window.addEventListener("hashchange", applyView);
