import { api } from "./api.js";
import { $, el } from "./dom.js";
import { formatAgo, timestamp } from "./format.js";
import { loadSetting, saveSetting } from "./settings.js";
import { showToast } from "./toast.js";

// Debug tab: read-only views of the database, the wiki's search index and runtime facts.
// Every value comes from tickets, agents or files, so it only goes in as text nodes.
const view = $("debug-view");
const CELL_CHARS = 80;
let active = false;
let table = loadSetting("kanban-debug-table") || "tickets";
let page = 0;
let filter = "";
let searchText = "";
let filterTimer;

function bytes(n) {
  if (n < 1024) return `${n} B`;
  if (n < 1024 ** 2) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1024 ** 2).toFixed(1)} MB`;
}

function section(title, note, ...children) {
  const node = el("section", "dbg-section");
  node.append(el("h2", "dbg-heading", title));
  if (note) node.append(el("p", "dbg-note", note));
  node.append(...children);
  return node;
}

function facts(data) {
  const list = el("dl", "dbg-facts");
  const add = (label, value, wide) => {
    const cell = el("div");
    if (wide) cell.className = "wide";
    const dd = el("dd");
    dd.append(value);
    cell.append(el("dt", "", label), dd);
    list.append(cell);
  };
  add("Database", el("code", "", data.database), true);
  add("Size", Object.entries(data.database_bytes).map(([name, n]) => `${name} ${bytes(n)}`).join(" · ") || "—");
  add("Schema revision", data.revision === data.head_revision ? `${data.revision} (latest)` : `${data.revision}, latest ${data.head_revision}`);
  add("Kanbot", data.version);
  add("SQLite · Python", `${data.sqlite_version} · ${data.python_version}`);
  const runner = data.runner;
  const state = el("span", "dbg-runner", runner.alive ? "Alive" : "Not running");
  state.dataset.alive = runner.alive ? "yes" : "no";
  const runnerText = el("span");
  runnerText.append(state);
  if (runner.seen_at) runnerText.append(`, heartbeat ${formatAgo(runner.age_seconds)}${runner.pid ? `, pid ${runner.pid}` : ""}`);
  add("Runner", runnerText);
  add("Runner data dir", data.runner_data_dir ? el("code", "", data.runner_data_dir) : "unknown until the runner checks in", true);
  return list;
}

function valueText(value) {
  if (value === null) return "NULL";
  return typeof value === "string" ? value : String(value);
}

// A grid cell, cut short; clicking a long one shows all of it in place.
function gridCell(value) {
  const td = el("td");
  const text = valueText(value);
  if (value === null) td.className = "dbg-null";
  if (text.length > CELL_CHARS) {
    const button = el("button", "dbg-cell", `${text.slice(0, CELL_CHARS)}…`);
    button.type = "button";
    button.title = "Show all of it";
    button.addEventListener("click", () => {
      const open = button.dataset.open === "yes";
      button.dataset.open = open ? "no" : "yes";
      button.textContent = open ? `${text.slice(0, CELL_CHARS)}…` : text;
      button.title = open ? "Show all of it" : "Show less";
    });
    td.append(button);
  } else {
    td.textContent = text;
  }
  return td;
}

function tablePicker(tables) {
  const nav = el("div", "dbg-tables");
  nav.setAttribute("role", "list");
  for (const t of tables) {
    const button = el("button", "dbg-table-button");
    button.type = "button";
    button.setAttribute("role", "listitem");
    if (t.name === table) button.setAttribute("aria-current", "true");
    button.append(el("span", "dbg-table-name", t.name), el("span", "dbg-table-count", t.rows.toLocaleString()));
    button.addEventListener("click", () => {
      table = t.name;
      page = 0;
      filter = "";
      saveSetting("kanban-debug-table", table);
      refreshDebug();
    });
    nav.append(button);
  }
  return nav;
}

function rowsView(info, data) {
  const wrap = el("div", "dbg-rows");
  const columns = el("p", "dbg-columns");
  info.columns.forEach((c, i) => {
    if (i) columns.append(" · ");
    columns.append(el("code", c.pk ? "dbg-pk" : "", c.name), ` ${c.type || "any"}${c.notnull ? " not null" : ""}`);
  });
  const bar = el("div", "dbg-bar");
  const search = el("input", "control dbg-filter");
  search.type = "search";
  search.placeholder = `Filter ${info.name}`;
  search.setAttribute("aria-label", `Filter ${info.name} by any column`);
  search.value = filter;
  search.addEventListener("input", () => {
    clearTimeout(filterTimer);
    filterTimer = setTimeout(() => { filter = search.value; page = 0; refreshDebug(true); }, 300);
  });
  const first = data.total ? data.page * data.per_page + 1 : 0;
  const last = Math.min(data.total, (data.page + 1) * data.per_page);
  const count = el("span", "dbg-count", `${first.toLocaleString()}–${last.toLocaleString()} of ${data.total.toLocaleString()}${data.order ? `, by ${data.order.replaceAll('"', "")}` : ""}`);
  const prev = el("button", "button", "Previous");
  prev.type = "button";
  prev.disabled = data.page === 0;
  prev.addEventListener("click", () => { page -= 1; refreshDebug(); });
  const next = el("button", "button", "Next");
  next.type = "button";
  next.disabled = last >= data.total;
  next.addEventListener("click", () => { page += 1; refreshDebug(); });
  bar.append(search, count, prev, next);

  const scroll = el("div", "dbg-scroll");
  const grid = el("table", "dbg-grid");
  const head = el("tr");
  for (const c of data.columns) head.append(el("th", "", c.name));
  const thead = el("thead");
  thead.append(head);
  const tbody = el("tbody");
  for (const row of data.rows) {
    const tr = el("tr");
    for (const value of row) tr.append(gridCell(value));
    tbody.append(tr);
  }
  grid.append(thead, tbody);
  scroll.append(grid);
  wrap.append(columns, bar, data.rows.length ? scroll : el("p", "dbg-note", filter ? "No rows match." : "No rows."));
  return wrap;
}

function snippetNode(snippet) {
  const node = el("span", "dbg-snippet");
  // The server marks matches with \x02 and \x03.
  for (const [index, part] of snippet.split(/[\x02\x03]/).entries()) {
    node.append(index % 2 ? el("mark", "", part) : part);
  }
  return node;
}

async function runSearch(holder) {
  if (!searchText.trim()) { holder.replaceChildren(); return; }
  try {
    const data = await api("GET", `/api/debug/search-index/search?q=${encodeURIComponent(searchText)}`);
    const parts = [el("p", "dbg-note", `MATCH ${data.match || "(nothing to match)"} · ${data.results.length} result${data.results.length === 1 ? "" : "s"}, best first. bm25 is lower for a better match.`)];
    if (data.results.length) {
      const list = el("ol", "dbg-results");
      data.results.forEach((r, i) => {
        const item = el("li");
        const head = el("div", "dbg-result-head");
        head.append(el("span", "dbg-rank", `#${i + 1}`), el("span", "dbg-score", `bm25 ${r.bm25.toFixed(3)}`), el("strong", "", r.title), el("code", "", `${r.project}/${r.path}`));
        item.append(head, snippetNode(r.snippet));
        list.append(item);
      });
      parts.push(list);
    }
    holder.replaceChildren(...parts);
  } catch (error) { holder.replaceChildren(el("p", "run-error", error.message)); }
}

function indexView(index) {
  const wrap = el("div", "dbg-index");
  const status = el("p", "dbg-index-state");
  status.dataset.built = index.built ? "yes" : "no";
  if (index.built) {
    status.append(el("strong", "", "Built"), ` ${timestamp(index.built_at)} · ${index.pages.length} page${index.pages.length === 1 ? "" : "s"}: `,
      Object.entries(index.by_project).map(([p, n]) => `${p} ${n}`).join(", ") || "none");
  } else {
    status.append(el("strong", "", "Not built yet."), " It's built on the first wiki search, or with Rebuild now.");
  }
  const rebuild = el("button", "button", "Rebuild now");
  rebuild.type = "button";
  rebuild.addEventListener("click", async () => {
    rebuild.disabled = true;
    try {
      await api("POST", "/api/debug/search-index/rebuild");
      showToast("Search index rebuilt");
    } catch (error) { showToast(error.message); }
    refreshDebug();
  });
  const head = el("div", "dbg-bar");
  head.append(status, rebuild);

  const form = el("form", "dbg-bar");
  const input = el("input", "control dbg-filter");
  input.type = "search";
  input.placeholder = "Search the index";
  input.setAttribute("aria-label", "Search the wiki index");
  input.value = searchText;
  const go = el("button", "button primary", "Search");
  go.type = "submit";
  const results = el("div");
  form.append(input, go);
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    searchText = input.value;
    runSearch(results);
  });
  if (searchText) runSearch(results);

  wrap.append(head, form, results);
  if (index.pages.length) {
    const pages = el("details", "dbg-pages");
    pages.append(el("summary", "", `Indexed pages (${index.pages.length})`));
    const scroll = el("div", "dbg-scroll");
    const grid = el("table", "dbg-grid");
    const headRow = el("tr");
    for (const name of ["Project", "Path", "Title", "Body"]) headRow.append(el("th", "", name));
    const thead = el("thead");
    thead.append(headRow);
    const tbody = el("tbody");
    for (const p of index.pages) {
      const tr = el("tr");
      tr.append(el("td", "", p.project), el("td", "", p.path), el("td", "", p.title), el("td", "dbg-num", bytes(p.size)));
      tbody.append(tr);
    }
    grid.append(thead, tbody);
    scroll.append(grid);
    pages.append(scroll);
    wrap.append(pages);
  }
  return wrap;
}

async function refreshDebug(keepFocus = false) {
  if (!active) return;
  try {
    const [runtime, tables, index] = await Promise.all([
      api("GET", "/api/debug"),
      api("GET", "/api/debug/tables"),
      api("GET", "/api/debug/search-index"),
    ]);
    if (!tables.some((t) => t.name === table)) table = tables[0]?.name;
    const query = new URLSearchParams({ page: String(page) });
    if (filter) query.set("q", filter);
    const rows = table ? await api("GET", `/api/debug/tables/${encodeURIComponent(table)}?${query}`) : null;
    $("banner").hidden = true;
    if (!active) return;
    const focused = keepFocus && document.activeElement?.classList.contains("dbg-filter");
    const body = el("div", "debug-body");
    const refresh = el("button", "button quiet", "Refresh");
    refresh.type = "button";
    refresh.addEventListener("click", () => refreshDebug());
    const intro = el("div", "dbg-intro");
    intro.append(el("p", "dbg-note", "Read-only: what's in the board's database and the wiki's search index, as they are now."), refresh);
    body.append(intro, section("Runtime", null, facts(runtime)));
    const info = tables.find((t) => t.name === table);
    const browse = el("div", "dbg-browse");
    browse.append(tablePicker(tables), info && rows ? rowsView(info, rows) : el("p", "dbg-note", "No tables."));
    body.append(section("SQLite tables", `${tables.length} tables. Newest rows first where a table has an id or created_at.`, browse));
    body.append(section("Wiki search index: keywords (SQLite FTS5), not vectors", "A keyword index (SQLite FTS5, in memory, ranked by bm25) of every linked project's CLAUDE.md, README.md and docs. There's no vector store or embeddings.", indexView(index)));
    view.replaceChildren(body);
    if (focused) {
      const input = view.querySelector(".dbg-rows .dbg-filter");
      input.focus();
      input.setSelectionRange(input.value.length, input.value.length);
    }
  } catch (error) {
    if (error instanceof TypeError) $("banner").hidden = false;
    else showToast(error.message);
  }
}

export function showDebug(show) {
  active = show;
  if (show) refreshDebug();
}
