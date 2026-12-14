---
not_a_source: true
last_updated: 2026-05-24
---

# Wiki — Categories (authoritative taxonomy)

> **This file is the authoritative source for the wiki's category taxonomy.** As of the 2026-05-13 schema decomposition, `lint_wiki.py` parses this file at runtime (see `load_authoritative_categories` in `.scripts/lint_wiki.py`) — the in-script `AUTHORITATIVE_CATEGORIES` constant is gone. To add a new category, edit this file + bump the schema version in [`AGENTS.md`](AGENTS.md) + add a [`SCHEMA_CHANGELOG.md`](SCHEMA_CHANGELOG.md) entry. See "Adding a new category" below.

Categories are an **enumerated, lint-enforced taxonomy**. Every page's `category:` frontmatter must be one of the values listed below.

`lint_wiki.py`'s `unknown_category` check rejects any page whose `category:` is outside this list with a hard error.

## Authoritative category list

- `people` — People whose work is cited or discussed. One page per person regardless of topical focus; slug uses `first-last` full name without honorifics or credentials. Type-axis category — co-locating all people avoids brittle re-shuffling as their coverage broadens.
- `general` — Placeholder until `/wiki-init` replaces this list with the wiki's own seed categories.

## Adding a new category

When a source introduces material that doesn't fit any existing category, the agent **does not silently create a new category**. The flow is:

1. **First, check if an existing category can absorb the page.** If `film-cameras` is now sharing space with notes on digital cameras, propose renaming it (`cameras`). Breadth > proliferation.
2. **If a new category is genuinely needed**, surface this to the user at the `/wiki-ingest` takeaway approval gate (step 11) under `### New categories proposed`. State:
   - The proposed category name (kebab-case)
   - Why existing categories don't fit
   - Which pages would go in it (must be ≥2 — never create a single-page category)
3. **The user must approve, and the schema must be edited.** When approved, the user (or the agent at the user's direction) edits **this file** (`CATEGORIES.md`) AND bumps the `Schema version` banner in [`AGENTS.md`](AGENTS.md) AND adds a [`SCHEMA_CHANGELOG.md`](SCHEMA_CHANGELOG.md) entry. Only after the schema bump can the agent create the new pages.
4. **Never create a category with a single page.** Either fold into an existing category or wait for a second source — the schema bump is itself gated on ≥2 pages worth of material.

## Parser format requirements

`lint_wiki.py`'s `load_authoritative_categories` parser expects:

- The literal section header `## Authoritative category list` (H2).
- Bullet lines of the form `` - `<slug>` — <description> ``: leading `- `, then a backtick-wrapped kebab-case slug, then the rest of the line.
- The list ends at the next `#`-prefixed header.

Keep the format consistent when adding entries — the parser is intentionally simple and will skip lines it can't parse.
