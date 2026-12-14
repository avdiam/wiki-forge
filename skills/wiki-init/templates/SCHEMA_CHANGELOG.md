# Schema changelog

One-line entry per schema-version bump. Newest first. The version is a prose banner — `> **Schema version:** N` — at the top of [`AGENTS.md`](AGENTS.md) (the canonical schema content). [`CLAUDE.md`](CLAUDE.md) is a one-line `@AGENTS.md` @-include pointer so Claude Code auto-loads the schema; the two are **not** byte-identical. `lint_wiki.py`'s `schema_doc_consistency` check guards the trio: the `AGENTS.md` banner must match the newest entry below, and `CLAUDE.md` must stay the `@AGENTS.md` pointer.

**Bump on breaking changes:** new required frontmatter field, renamed page type, removed operation, changed slug format, category-structure change, **category-list addition or removal** (the list is enumerated and lint-enforced). **Don't bump on:** template tweaks, rule clarifications, prose edits to existing rules, helper-script changes, agent/skill playbook edits.

When you bump, also update the `> **Schema version:**` banner in `AGENTS.md`, and add the new entry below.

---

- **v4 (<DATE>):** Initial schema, installed by `/wiki-init` from the wiki-forge templates. Versions 1–3 are the template's own history, not this wiki's; the next breaking change is v5.
