import { api } from "./api.js";
import { $, el } from "./dom.js";
import { showToast } from "./toast.js";

// Wiki tab: each linked project's CLAUDE.md, README.md and docs/ pages, read in place from
// its repository. Page text comes from repositories, so it's turned into DOM nodes by a
// small Markdown renderer and never goes through innerHTML.
const view = $("wiki-view");
let active = false;
let wiki = [];
let current = null; // { project, path }

// Inline Markdown: `code`, **bold**, *emphasis* and [links](https://...).
function inline(text) {
  const nodes = [];
  const pattern = /(`[^`]+`)|(\*\*[^*]+\*\*)|(\*[^*\s][^*]*\*)|(\[[^\]]+\]\([^)\s]+\))/g;
  let last = 0;
  for (const match of text.matchAll(pattern)) {
    if (match.index > last) nodes.push(document.createTextNode(text.slice(last, match.index)));
    const token = match[0];
    if (match[1]) nodes.push(el("code", "", token.slice(1, -1)));
    else if (match[2]) nodes.push(el("strong", "", token.slice(2, -2)));
    else if (match[3]) nodes.push(el("em", "", token.slice(1, -1)));
    else {
      const [, label, href] = token.match(/^\[([^\]]+)\]\(([^)\s]+)\)$/);
      if (/^https?:\/\//.test(href)) {
        const link = el("a", "", label);
        link.href = href;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        nodes.push(link);
      } else {
        nodes.push(el("span", "wiki-local-link", label));
      }
    }
    last = match.index + token.length;
  }
  if (last < text.length) nodes.push(document.createTextNode(text.slice(last)));
  return nodes;
}

// A Markdown table: the first row is the header, and a |---| row under it is skipped.
function table(rows) {
  const cells = (row) => row.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());
  const wrap = el("div", "wiki-table");
  const node = el("table");
  const [head, ...rest] = rows;
  const tr = el("tr");
  for (const cell of cells(head)) {
    const th = el("th");
    th.append(...inline(cell));
    tr.append(th);
  }
  const thead = el("thead");
  thead.append(tr);
  const tbody = el("tbody");
  for (const row of rest) {
    if (/^\|?\s*:?-{2,}/.test(row.trim())) continue;
    const line = el("tr");
    for (const cell of cells(row)) {
      const td = el("td");
      td.append(...inline(cell));
      line.append(td);
    }
    tbody.append(line);
  }
  node.append(thead, tbody);
  wrap.append(node);
  return wrap;
}

function render(markdown) {
  const out = el("div", "wiki-page");
  const lines = markdown.replace(/\r\n/g, "\n").split("\n");
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (line.startsWith("```")) {
      const code = [];
      for (i++; i < lines.length && !lines[i].startsWith("```"); i++) code.push(lines[i]);
      i++;
      out.append(el("pre", "wiki-code", code.join("\n")));
      continue;
    }
    const heading = line.match(/^(#{1,6})\s+(.*)$/);
    if (heading) {
      const node = el(`h${Math.min(heading[1].length + 1, 6)}`);
      node.append(...inline(heading[2]));
      out.append(node);
      i++;
      continue;
    }
    if (/^\s*([-*]|\d+\.)\s+/.test(line)) {
      const ordered = /^\s*\d+\./.test(line);
      const list = el(ordered ? "ol" : "ul");
      while (i < lines.length && /^\s*([-*]|\d+\.)\s+/.test(lines[i])) {
        let item = lines[i].replace(/^\s*([-*]|\d+\.)\s+/, "");
        // Indented lines carry on the item.
        for (i++; i < lines.length && /^\s{2,}\S/.test(lines[i]) && !/^\s*([-*]|\d+\.)\s+/.test(lines[i]); i++) {
          item += ` ${lines[i].trim()}`;
        }
        const li = el("li");
        li.append(...inline(item));
        list.append(li);
      }
      out.append(list);
      continue;
    }
    if (line.startsWith("|")) {
      const rows = [];
      for (; i < lines.length && lines[i].startsWith("|"); i++) rows.push(lines[i]);
      out.append(table(rows));
      continue;
    }
    if (line.startsWith(">")) {
      const quote = [];
      for (; i < lines.length && lines[i].startsWith(">"); i++) quote.push(lines[i].replace(/^>\s?/, ""));
      const node = el("blockquote");
      node.append(...inline(quote.join(" ")));
      out.append(node);
      continue;
    }
    if (!line.trim()) { i++; continue; }
    const para = [];
    for (; i < lines.length && lines[i].trim() && !/^(#|```|>|\||\s*([-*]|\d+\.)\s)/.test(lines[i]); i++) {
      para.push(lines[i].trim());
    }
    const p = el("p");
    p.append(...inline(para.join(" ")));
    out.append(p);
  }
  return out;
}

async function openPage(project, path) {
  current = { project, path };
  renderShell();
  const holder = $("wiki-content");
  try {
    const page = await api("GET", `/api/wiki/${encodeURIComponent(project)}/page?path=${encodeURIComponent(path)}`);
    if (current?.project !== project || current?.path !== path) return;
    const head = el("div", "wiki-page-head");
    head.append(el("span", "wiki-crumb", `${project} / ${path}`));
    holder.replaceChildren(head, render(page.text));
  } catch (error) {
    holder.replaceChildren(el("p", "run-error", error.message));
  }
}

async function fileTicket(project) {
  try {
    const ticket = await api("POST", `/api/wiki/${encodeURIComponent(project)}/claude-md-ticket`, {});
    showToast(`Filed #${ticket.id} in ${project}. Open it to run an agent on it.`);
  } catch (error) { showToast(error.message); }
}

function sidebar() {
  const nav = el("nav", "wiki-nav");
  nav.setAttribute("aria-label", "Wiki pages");
  for (const entry of wiki) {
    const group = el("section", "wiki-project");
    const head = el("div", "wiki-project-head");
    head.append(el("h2", "", entry.project));
    if (entry.missing_sections.length) {
      const note = entry.has_claude_md
        ? `CLAUDE.md lacks ${entry.missing_sections.length} template section${entry.missing_sections.length === 1 ? "" : "s"}`
        : "No CLAUDE.md";
      const flag = el("span", "wiki-flag", note);
      flag.title = entry.missing_sections.join(", ");
      const fix = el("button", "wiki-fix", "File a ticket");
      fix.type = "button";
      fix.title = "Create a ticket to write it from the template";
      fix.addEventListener("click", () => fileTicket(entry.project));
      head.append(flag, fix);
    }
    group.append(head);
    const list = el("ul");
    for (const page of entry.pages) {
      const item = el("li");
      const link = el("button", "wiki-link", page.path);
      link.type = "button";
      if (current?.project === entry.project && current?.path === page.path) link.setAttribute("aria-current", "page");
      link.addEventListener("click", () => openPage(entry.project, page.path));
      item.append(link);
      list.append(item);
    }
    if (!entry.pages.length) list.append(el("li", "reviews-note", "No pages"));
    group.append(list);
    nav.append(group);
  }
  if (!wiki.length) nav.append(el("p", "reviews-note", "Link projects to repositories in Projects to see their wikis."));
  return nav;
}

async function runSearch(query) {
  const holder = $("wiki-content");
  current = null;
  if (!query.trim()) { holder.replaceChildren(el("p", "reviews-note", "Pick a page, or search them all.")); return; }
  try {
    const results = await api("GET", `/api/wiki/search?q=${encodeURIComponent(query)}`);
    const list = el("ul", "wiki-results");
    for (const result of results) {
      const item = el("li");
      const link = el("button", "wiki-link", `${result.project} / ${result.path}`);
      link.type = "button";
      link.addEventListener("click", () => openPage(result.project, result.path));
      const snippet = el("p", "wiki-snippet");
      // The server marks matches with \x02 and \x03.
      for (const [index, part] of result.snippet.split(/[\x02\x03]/).entries()) {
        snippet.append(index % 2 ? el("mark", "", part) : document.createTextNode(part));
      }
      item.append(link, snippet);
      list.append(item);
    }
    holder.replaceChildren(results.length ? list : el("p", "reviews-note", "No pages match."));
  } catch (error) {
    holder.replaceChildren(el("p", "run-error", error.message));
  }
}

function renderShell() {
  const existing = $("wiki-content");
  const body = el("div", "wiki-body");
  const search = el("input", "control wiki-search");
  search.type = "search";
  search.placeholder = "Search every project's wiki";
  search.id = "wiki-search";
  let timer;
  search.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(() => runSearch(search.value), 200); });
  const content = existing ?? el("div", "wiki-content");
  content.id = "wiki-content";
  const main = el("div", "wiki-main");
  main.append(search, content);
  body.append(sidebar(), main);
  const previous = $("wiki-search")?.value;
  view.replaceChildren(body);
  if (previous) search.value = previous;
  if (!existing) content.append(el("p", "reviews-note", "Pick a page, or search them all."));
}

async function refreshWiki() {
  if (!active) return;
  try {
    wiki = await api("GET", "/api/wiki");
    renderShell();
    $("banner").hidden = true;
  } catch {
    $("banner").hidden = false;
  }
}

export function showWiki(show) {
  active = show;
  if (show) refreshWiki();
}
