# Wiki

The **Wiki** tab shows each linked project's `CLAUDE.md`, `README.md`, `docs/*.md` and `learnings/*.md`, read in place from its repository. The pages stay versioned with the code, and agents keep loading `CLAUDE.md` as usual, so there's one copy of the context rather than two.

- **Search** across every project's pages with the box at the top, or with `GET /api/wiki/search?q=words`. It uses SQLite's built-in full-text search, so there's nothing to install and no model to download. Agents can use it to find shared context before starting work.
- **Template:** each `CLAUDE.md` is checked against a common outline: Purpose, Run and test, Layout, Conventions, Decisions, Gotchas and Kanbot. A project without one, or missing sections, is marked, and **File a ticket** creates a ticket to write it, with the template in its description. Run an agent on that ticket, and the new `CLAUDE.md` arrives through the usual review.
- **Editing:** pages are files in the repository. Agents edit them like any other file, on their branch, so wiki changes are reviewed like code. Kanbot itself never writes to them.

`GET /api/wiki/template?project=name` returns the template.

Semantic search with embeddings isn't included: it would need an embedding model, downloaded or as a paid API, and a vector extension for SQLite. Keyword search covers the pages well while they're this size.
