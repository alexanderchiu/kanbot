import { $, board } from "./dom.js";
import { showAgents } from "./agents.js";
import { showProjects } from "./projects.js";
import { showReviews } from "./reviews.js";
import { showStats } from "./stats.js";
import { showWiki } from "./wiki.js";

// The header switch: the hash picks the board, Stats, Agents, Reviews, Wiki or Projects.
const VIEWS = { "#stats": "stats", "#agents": "agents", "#reviews": "reviews", "#wiki": "wiki", "#projects": "projects" };

export const currentView = () => VIEWS[location.hash] ?? "board";

export function applyView() {
  const view = currentView();
  document.body.dataset.view = view;
  board.hidden = view !== "board";
  $("stats-view").hidden = view !== "stats";
  $("agents-view").hidden = view !== "agents";
  $("projects-view").hidden = view !== "projects";
  $("reviews-view").hidden = view !== "reviews";
  $("wiki-view").hidden = view !== "wiki";
  for (const name of ["board", "stats", "agents", "reviews", "wiki", "projects"]) {
    const link = $(`view-${name}`);
    if (name === view) link.setAttribute("aria-current", "page"); else link.removeAttribute("aria-current");
  }
  showStats(view === "stats");
  showAgents(view === "agents");
  showProjects(view === "projects");
  showReviews(view === "reviews");
  showWiki(view === "wiki");
}

window.addEventListener("hashchange", applyView);
