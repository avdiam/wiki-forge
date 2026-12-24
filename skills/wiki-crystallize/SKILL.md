---
name: wiki-crystallize
description: Extract the standalone atomic facts a filed synthesis page surfaced and merge them into the existing concept/entity pages that were missing them — turning a synthesis from a new leaf node into a write-side reinforcer of the prior graph. The 4th canonical wiki operation (Ingest → Query → Summarize → Crystallize → Lint). Use when the user runs /wiki-crystallize with a synthesis slug, says "crystallize this synthesis", "extract the facts from this synthesis into the concept pages", or wants a saved query answer to strengthen the rest of the wiki. Also chained from /wiki-query, when the user accepts its offer or passes --crystallize. Human-gated: nothing is written, and no page created, before the user approves the fact table.
argument-hint: "<synthesis-slug> [--trigger prompt|flag]"
---

# wiki-crystallize

Crystallization lifts the **atomic standalone facts** a synthesis page surfaced
and merges each into the **existing** concept/entity page that should own it,
with trace-determined provenance and a `{#claim-id}` anchor. A `/wiki-query`
synthesis is a new leaf node; crystallization makes it a *write-side reinforcer*
of the prior knowledge graph (Ghumare's framing — [[rohit-ghumare]] Stream 10).

*Architecturally: (inline orchestration — the model lifts + routes the
facts, `crystallize.py` mechanizes provenance/dedup/anchors, the main session
applies the approved merges inline per Path 1 of the subagent-HITL doc). design
`dev/2026-06-16-crystallization-v1-design.md`, v2 in s164.*

**Hard boundaries:**
- **It may be offered, never auto-run.** `/wiki-query` scores each page it files
  and offers to crystallize a novel one; the user's yes only starts this workflow.
- **Merge first, create rarely.** Facts merge into EXISTING pages. A fact with no
  home may propose a new page, which must clear the schema's new-page bar and get
  its own approval at the gate. Otherwise it is *reported* as unhomed.
- **Human-gated fan-out.** Nothing is written until the user approves the full
  fact→page table — the backfire-mode guard against a bad synthesis fanning out
  across pages and needing a multi-page rollback.

## Workflow

### 1. Locate the wiki, vault, and synthesis page
Find the wiki root (look for `wiki/CLAUDE.md` in the current dir or upward); the raw
vault is its sibling `vault/`. The synthesis page is `wiki/pages/syntheses/<slug>.md`.
If it doesn't exist, list the available synthesis slugs (`pages/syntheses/*.md`) and ask.
Accept any filed synthesis — including `/wiki-summarize` coverage reports (`subtype:
coverage-report`), though those are usually thin on novel atomic facts.

`--trigger prompt` or `--trigger flag` means `/wiki-query` started this run; with
neither, the trigger is `manual`. Keep it for step 9.

### 2. Read the synthesis page in full
You need its full body (the narrative facts) and its `sources:` frontmatter (the
evidence base INFERRED facts inherit).

Then score it, unless `/wiki-query` already did in this conversation:
```bash
python "${CLAUDE_PLUGIN_ROOT}/scripts/crystallize.py" wiki <synthesis-slug> --novelty --json
```
Keep `score` and the lengths of `novel_inferred` and `novel_quotes` for step 9; a
merge changes them. The `prompt` field is `/wiki-query`'s; ignore it here.

### 3. Extract candidate atomic facts (your judgment — not scriptable)
Lift **atomic, standalone, declarative** factual claims from the narrative — the
kind that belong as a bullet on a concept/entity page, NOT narrative connective
tissue, questions, recommendations, or meta-commentary about the synthesis itself.

- **Bias hard toward facts MISSING from existing pages.** A synthesis is built from
  pages that already exist; most of its prose is already on those pages. Crystallization
  is about the *new* atomic facts the synthesis surfaced or sharpened — not re-merging
  what it drew from. The script's dedup pass is a backstop, not a substitute for this judgment.
- **Start from the novelty list** (step 2): its claims and quotes are on no
  concept, entity or comparison page yet. It is a lead, not the answer: it only sees
  tagged claims and direct quotes, so read the page for others, and drop any listed
  line that is not a standalone fact.
- One fact per claim. Keep each as a single clean sentence (it becomes a claim bullet verbatim).
- Aim for a handful of high-value facts, not an exhaustive shred. Fewer good facts beat many weak ones.

### 4. Route each fact to an existing home (merge-only)
For each candidate, find the best existing concept/entity page using the established
discovery machinery — do **not** guess slugs:
```bash
grep -ril "<key term>" wiki/pages/concepts wiki/pages/entities wiki/pages/comparisons
PYTHONPATH="${CLAUDE_PLUGIN_DATA}/pylib" python "${CLAUDE_PLUGIN_ROOT}/scripts/hybrid_search.py" wiki "<fact>" --top 5
```
Assign each fact a `target` slug, or `null` if no existing page is a genuine home.
Don't route a fact to a page it doesn't actually belong on just to avoid `null` — a
precise `unhomed` report is more useful than a bad merge.

**Propose a new page only when all three hold:** the search above found no page on
the subject under any name; the fact's sources say more than 3 sentences of *unique*
things about it; and you expect later sources to add to it. Then give the
`null`-target fact a `new_page`: `slug`, `title`, `type` (`concept` or `entity`) and
optional `terms` (other names the sources use). It also needs `sources`. The planner
counts the sentences that name the subject and refuses thin ones; uniqueness and
worth are yours to judge. Most runs should propose none.

Also give each fact its `sources`: the source-page slugs (a source page's slug is
its vault file stem) that the synthesis cites **for that claim**, read off the
citations in the paragraph you lifted it from. The planner uses them only if the
fact turns out INFERRED; it never falls back to the synthesis's whole `sources:`
list, so an INFERRED fact without them lands with no sources and is flagged.

### 5. Build the mechanical merge plan
Write the routed facts to a temp file as a JSON list of
`{"fact": "...", "target": "slug-or-null", "sources": ["source-slug", ...]}`, plus
`"new_page": {"slug": "...", "title": "...", "type": "concept", "terms": ["..."]}`
on a fact that proposes one, and run
the planner (creates `.claude/tmp/` if absent):
```bash
mkdir -p .claude/tmp
cat > .claude/tmp/crystallize-facts.json <<'JSON'
[ {"fact": "...", "target": "...", "sources": ["..."]}, ... ]
JSON
python "${CLAUDE_PLUGIN_ROOT}/scripts/crystallize.py" wiki <synthesis-slug> \
  --facts-json .claude/tmp/crystallize-facts.json --vault vault --json
```
The planner returns, per fact, a `status` (`merge` / `create` / `already_present` /
`unhomed`; a refused `new_page` comes back `unhomed` with the reason in `note`) and
for `merge` and `create`:
- the trace-determined `tag` (""=EXTRACTED, or `*[INFERRED]*`) and `provenance`:
  `verbatim` (the whole fact is in a source), `quoted` (a quoted span of ≥ 4 content
  words is; the row carries a `quote_line`), or `synthesized`;
- `sources`, `sources_to_add` and `source_basis`: `trace`, `coordinator` (your
  per-fact `sources`), `fuzzy-evidence` (synthesis sources the fact overlaps), or
  `none` (also `needs_sources: true`); `unresolved_sources` lists slugs it could not find;
- `claim_id` and the ready-to-insert `claim_line`. `claim_id` is `null` (with an
  `anchor_note`) for an INFERRED fact merged into a page that will cite more than one
  source: no quote can pin it there, so `cascade_review` would flag the anchor
  `unattributable`.

`new_pages` lists each page to create once: `path`, `title`, `type`, `sources`,
`coverage` (sentences naming the subject, per source), `single_source`, and
`name_quote` + `name_quote_source`.

It does NOT write anything.

### 6. Present the fan-out approval gate (HITL — non-skippable)
Show the plan as a table the user can audit before any write:

```
Crystallizing [[<synthesis-slug>]] → N facts

| # | Fact | → Page | Tag | Source(s) | claim-id |
|---|------|--------|-----|-----------|----------|
| 1 | <fact> | [[target]] | EXTRACTED | [[src]] | claim-… |
| 2 | <fact> | [[target]] | EXTRACTED (quoted) | [[src]] + quote | claim-… |
| 3 | <fact> | [[target]] | INFERRED  | [[src]] (coordinator) | — (multi-source page) |
| 4 | <fact> | [[target]] | INFERRED  | ⚠ none: pass sources | claim-… |

New pages (each needs your yes):
| Page | Holds facts | Sources | Coverage | Status |
|------|-------------|---------|----------|--------|
| CREATE pages/concepts/<slug>.md | 5, 6 | [[src]] | 7 sentences | single source: verify: true |

Already on target page (skipped): <fact> → [[page]]
Unhomed (not written): <fact> (<note, if a page was refused>)

Approve all / edit (drop #, retarget #, reword #, no new page <slug>) / cancel?
```
Leave the new-pages table out when there are none. Refusing a page makes its facts
unhomed unless the user retargets them.

Wait for the user's reply. Apply edits (drop, retarget, reword, change sources) and
re-run step 5 for the changed rows before writing: a source change can flip whether
an INFERRED row keeps its anchor. **Never write before approval** — this gate is the
whole backfire-mode protection.

### 7. Apply the approved merges inline
For each approved `merge` row, edit its target page:
- Insert `claim_line` as a bullet under the most appropriate existing section
  (entity → `## Key attributes`; concept → `## Evidence` or the most relevant
  section; create the section only if none fits). Place it where it reads naturally.
  Insert it as given: a row with `claim_id: null` gets no anchor, so don't add one.
- If the row has a `quote_line`, put it on the line directly under the bullet
  (required, not optional: it is what attributes a `quoted` fact for `cascade_review`).
- Add each path in `sources_to_add` to the page's `sources:` frontmatter.
- Bump the page's `last_updated:` to today; nudge `confidence:` upward only if a new
  corroborating source was added (same discipline as ingest edits).
- For an EXTRACTED fact, optionally attach the verbatim source quote as an inline
  `> "…" — [[source]]` blockquote under the bullet — this gives the A3 cascade an
  inline-attribution pin (most precise) instead of relying on the verbatim-trace tier.
  Worth it for claims likely to be contested; skip for routine facts.

For each approved new page, Read `wiki/AGENTS.md` § Creating new pages, § Templates
and § Writing preferences first, then:
- Write it at the plan's `path` from the schema's concept or entity template, with
  the plan's `sources`. Its text comes from those sources: read what they say about
  the subject and write what they support. Its `create` rows go in as given, like a
  merge. Leave out template sections you have nothing for.
- An entity page carries `> "<name_quote>" — [[<name_quote_source>]]` below its H1.
- `single_source: true` → `confidence: 0.5`, `verify: true`,
  `stub_origin: single-source` and the schema's verbatim single-source callout.
- Link to it from at least one related existing page, or it lands as an orphan.

Group edits per page (one Edit pass per target). Do not touch the synthesis page
itself or any vault source.

### 8. Regenerate index, commit, lint, log
```bash
python "${CLAUDE_PLUGIN_ROOT}/scripts/update_index.py" wiki
git add <each edited or created page path> pages/indexes/ .meta/categories-index.json .meta/index_stats.json  # run from wiki/; never git add -A
git commit -m "crystallize: <synthesis-slug> → <N> facts into <M> pages"
python "${CLAUDE_PLUGIN_ROOT}/scripts/lint_wiki.py" wiki --summary   # compact post-op lint (never --json: ~170 KB)
python "${CLAUDE_PLUGIN_ROOT}/scripts/append_log.py" crystallize \
  --title "<synthesis-slug> → <N> facts" \
  --created "<comma-sep new page paths, or omit>" \
  --updated "<comma-sep target page paths>" \
  --commit "<hash>" --wiki wiki
```
Surface any new lint findings the merges introduced (e.g. a fresh `claim_id_issues`
or `excessive_ambiguous` flag, or a new page listed as an orphan) in the closing report; fix or note them.
Delete the temp file: `rm -f .claude/tmp/crystallize-facts.json`.

Then commit the log entry on its own (`git add log.md`, `git commit -m "crystallize: log"`).

### 9. Record the decision
One call writes the `crystallize_log.jsonl` row and commits it as `crystallize:
telemetry`. Run it for every outcome, including a cancelled table:
```bash
python "${CLAUDE_PLUGIN_ROOT}/scripts/close_operation.py" crystallize --wiki wiki \
  --synthesis <synthesis-slug> --trigger <prompt|flag|manual> --action <applied|cancelled|no_facts> \
  --novelty-score <score> --novel-inferred <n> --novel-quotes <n> \
  --facts-proposed <n> --merged <n> --created <n> --pages-created "<comma-sep slugs>" \
  --already-present <n> --unhomed <n> --commit-hash <hash>
```
- `--merged` and `--created` count the facts written, after the user's edits.
- Leave out `--created` and `--pages-created` when no page was created. Unless the
  action is `applied`, leave out `--merged` and `--commit-hash` too.
- `no_facts`: nothing was left to propose after extraction and dedup.

These rows are how the novelty threshold gets tuned, so report `warnings` but never
fail the operation over them.

### 10. Report
Summarize: facts merged (with target pages + tags), pages created, facts skipped as
already-present, facts left unhomed (the user's queue to decide on later), and the
commit hash. If a fact was left unhomed for thin coverage and clearly deserves a
page, suggest a source to capture.

## Rules
- **Merge first.** A new page needs the planner's `create` status AND the user's yes to
  that row. Never create one the planner refused; report the fact as unhomed.
- **Human-gated.** The step-6 fan-out table is non-skippable. No writes before approval.
- **Provenance is trace-determined, never guessed.** The planner pins EXTRACTED facts
  (whole-fact or quoted-span verbatim hits) to a specific source (∩ the synthesis's own
  sources — the S5 guard) and tags the rest `*[INFERRED]*` against per-fact evidence,
  never the synthesis's whole `sources:` list. Don't override its tagging or anchors
  by hand without a reason.
- **Don't re-merge what the synthesis drew from.** Extraction (step 3) targets *novel*
  atomic facts; the dedup pass is a backstop, not the filter.
- **Untagged = EXTRACTED.** A verbatim-traced fact carries no marker, only its `{#claim-id}`
  (the implicit-EXTRACTED convention). Only synthesized facts get `*[INFERRED]*`.
- **One commit for the operation**, message `crystallize: <slug> → N facts into M pages`.
- **Vault is immutable** and the **synthesis page is the origin** — neither is edited here.
- **Every decision is logged.** `log.md` records what was written; `crystallize_log.jsonl`
  also records offers declined and tables cancelled.
