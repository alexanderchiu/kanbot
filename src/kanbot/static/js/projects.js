import { api } from "./api.js";
import { onChange } from "./live.js";
import { $, el } from "./dom.js";
import { showToast } from "./toast.js";

// Projects view: link each project tag to its local repository, for agents run by Kanbot.
// Project text only ever goes in as text nodes.
const view = $("projects-view");
let active = false;
let editing = false;

function field(label, input, hint) {
  const wrap = el("label", "project-field");
  wrap.append(el("span", "project-label", label), input);
  if (hint) wrap.append(el("span", "project-hint", hint));
  return wrap;
}

function input(name, value, attrs = {}) {
  const node = el("input", "control");
  node.name = name;
  node.value = value ?? "";
  Object.assign(node, attrs);
  return node;
}

function statusText(project) {
  if (!project.registered) return project.suggested_path ? "Not linked, folder found" : "Not linked";
  return project.repo_status === "ok" ? "Linked" : `Linked, ${project.repo_status}`;
}

function projectCard(project) {
  const card = el("form", "project-card");
  card.dataset.linked = project.registered ? (project.repo_status === "ok" ? "ok" : "broken") : "no";
  const head = el("div", "project-head");
  head.append(
    el("h2", "", project.name),
    el("span", "project-count", `${project.open} open of ${project.tickets}`),
    el("span", "project-status", statusText(project)),
  );
  const path = input("repo_path", project.repo_path ?? project.suggested_path ?? "", {
    placeholder: "/path/to/repository", spellcheck: false, required: true,
  });
  const branch = input("base_branch", project.base_branch, { placeholder: "current branch", spellcheck: false });
  const agents = input("max_agents", project.max_agents ?? 1, { type: "number", min: 0, max: 10 });
  const pickup = el("input", "switch");
  pickup.type = "checkbox";
  pickup.name = "auto_pickup";
  pickup.checked = Boolean(project.auto_pickup);
  const pickupWrap = el("span", "project-switch");
  pickupWrap.append(pickup, el("span", "", pickup.checked ? "On" : "Off"));
  pickup.addEventListener("change", () => { pickupWrap.lastChild.textContent = pickup.checked ? "On" : "Off"; });
  const tools = el("textarea", "control project-tools");
  tools.name = "allowed_tools";
  tools.value = project.allowed_tools ?? "";
  tools.rows = 3;
  tools.spellcheck = false;
  tools.placeholder = "Bash(uv run pytest:*)\nBash(npm test:*)";
  const fields = el("div", "project-fields");
  fields.append(
    field("Repository", path),
    field("Base branch", branch),
    field("Agents at once", agents, "0 pauses agents here"),
    field("Auto pickup", pickupWrap, "Run ready tickets without asking"),
    field("Allowed tools", tools, "Claude Code permission rules, one per line"),
  );
  const actions = el("div", "project-actions");
  const save = el("button", "button primary", project.registered ? "Save" : "Link");
  save.type = "submit";
  actions.append(save);
  if (project.registered) {
    const remove = el("button", "button danger", "Unlink");
    remove.type = "button";
    remove.addEventListener("click", async () => {
      try {
        await api("DELETE", `/api/projects/${encodeURIComponent(project.name)}`);
        showToast(`Unlinked ${project.name}`);
        editing = false;
        refreshProjects();
      } catch (error) { showToast(error.message); }
    });
    actions.append(remove);
  }
  card.append(head, fields, actions);
  card.addEventListener("input", () => { editing = true; });
  card.addEventListener("submit", async (event) => {
    event.preventDefault();
    const body = {
      repo_path: path.value.trim(),
      base_branch: branch.value.trim() || null,
      max_agents: Number(agents.value),
      allowed_tools: tools.value,
      auto_pickup: pickup.checked,
    };
    try {
      await api("PUT", `/api/projects/${encodeURIComponent(project.name)}`, body);
      showToast(`Saved ${project.name}`);
      editing = false;
      refreshProjects();
    } catch (error) { showToast(error.message); }
  });
  return card;
}

function render(projects) {
  const body = el("div", "projects-body");
  body.append(el("p", "projects-note",
    "Link each project to its repository on this machine. Agents run by Kanbot work in a separate"
    + " branch of that repository, starting from the base branch."));
  if (!projects.length) body.append(el("p", "projects-empty", "No projects yet. Tag a ticket with a project first."));
  const linked = projects.filter((p) => p.registered), unlinked = projects.filter((p) => !p.registered);
  for (const project of [...linked, ...unlinked]) body.append(projectCard(project));
  view.replaceChildren(body);
}

async function refreshProjects() {
  if (!active || document.hidden) return;
  try {
    const projects = await api("GET", "/api/projects");
    // Don't throw away what's being typed.
    if (active && !editing) render(projects);
    $("banner").hidden = true;
  } catch {
    $("banner").hidden = false;
  }
}

export function showProjects(show) {
  active = show;
  editing = false;
  if (show) refreshProjects();
}

onChange(["tickets"], () => refreshProjects());
document.addEventListener("visibilitychange", () => refreshProjects());
