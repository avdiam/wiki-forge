# wiki-query — structured templates (`--template`) and output formats (`--format`)

> `/wiki-query --template <name>` passes this file's absolute path as `Template instructions:` with `Template: <name>`; the librarian follows the matching section (Path A inline: the main session does). The playbook's step 1, the citation, contradiction and confidence rules of step 3, the footer (step 5) and Rules still apply. Only the read set, the answer's shape and the filing details change. A `--format` value changes only the shape and can be combined with any question or template.

**Overlap guard.** `/wiki-summarize` audits *one topic* in five sections, including Disagreements and Coverage gaps. These templates must stay different. `gaps` is wiki-wide and ranks what's missing. `debate` argues one disagreement as two steelman positions instead of listing callouts. `insight` commits to one claim. If an answer starts to look like a topic audit, it belongs in `/wiki-summarize`.

## Template: gaps

*"Which important topics are missing or thin?"* across the whole wiki. No topic.

**Read set.** The dispatch carries the `query_template_signals.py gaps` brief:
- `load_bearing_thin`: heavily linked pages with thin evidence
- `thin_categories`: authoritative categories with 0–2 pages
- `weak_queries`: past questions the wiki answered poorly

Read the frontmatter and summary (`limit: 15`) of the top ~8 `load_bearing_thin` pages and of every page in a thin category. Read a page in full only to confirm that a gap is real, for example that a hub's single source really carries its whole claim set. Don't run hybrid search, and don't grep for more pages.

**Shape.**
```markdown
## Biggest gaps
<3–6 ranked gaps. Each: what's thin, the evidence (inbound count, sources,
verify flag, category size, or a weak past query, quoted), and why it matters
(what links to it or what depends on it).>

## Next moves
<One line per gap: `/wiki-corroborate` for verify-flagged hubs, `/wiki-capture`
for an empty category or an unanswered question, `/wiki-summarize <topic>`
where a topic needs a closer audit.>
```
Group related signals into one gap: three thin pages on the same subtopic are one gap, not three. A weak past query counts as a gap only when the read pages still don't answer it.

**Coverage-gap protocol:** the answer *is* the gap list, so don't fire the dual `/wiki-capture` + web-search onramp. Next moves replaces it.

**Filing.** Always offer it; this template is exempt from the trivial-answer gate, like coverage reports. Write to `pages/syntheses/wiki-gaps.md` with `subtype: gap-report` and title `"Wiki gaps — <YYYY-MM-DD>"`. Re-runs **overwrite** it (use `Write`), because the report is a dated snapshot.

## Template: debate

*"What is the strongest disagreement between my sources?"*, with an optional topic.

**Read set.** The dispatch carries the `query_template_signals.py debate` brief: `typed_pairs` (typed `contradicts:` pairs, callout-bearing first) and `callout_pages` (pages carrying a `Contradiction Detected` callout).
- **No topic:** the brief is wiki-wide. Pick the strongest disagreement: the one with the most linked pages behind it, both sides sourced, and still unresolved.
- **With a topic:** the dispatch also lists the hybrid-search pages, and the brief is scoped to them. If the brief has no pair or callout, look for a *soft* disagreement in the read pages: two sources that recommend different things, or frame the topic in incompatible ways. If there's none, say so plainly and stop. Don't manufacture a debate.

**Per-position reads (both modes, required before writing).** Read the page that carries the disagreement; a large hub may be read in sections around the callout. Then read **each position's own `pages/sources/` page in full**, meaning the source page its claims come from, not another page's summary of it. Add further cited sources up to ~8 pages in total. A position you know only through another page is secondhand: read its source page, or, if it has none, mark that position's section `(secondhand: via [[page]])`. One position read firsthand and the other secondhand is not a steelman.

**Shape.**
```markdown
## The disagreement
<One sentence: what exactly the sides disagree on, and why it matters.>

## Position A — <short label>
<The strongest version of this side, with its evidence. Cite every claim.>

## Position B — <short label>
<Same, for the other side.>

## What would settle it
<What evidence or test would decide it, and what the wiki currently leans
toward and why (or "the wiki doesn't take a side").>
```
Steelman both sides: each section should be one its own proponents would sign. Keep your own lean out of the position sections and put it in the last one. In wiki-wide mode, end with one line naming the runner-up disagreements (their slugs) so the user can re-run with a topic.

**Filing.** The normal trivial-answer gate applies. Write to `pages/syntheses/<topic-slug>-debate.md` (wiki-wide: `<side-a>-vs-<side-b>-debate.md`) with `subtype: debate`.

## Template: insight

*"What single idea ties topic X together?"* A topic is required.

**Read set.** Normal `/wiki-query` retrieval: the dispatch lists the hybrid-search pages for the topic. Read them as usual (cap ~8).

**Shape.**
```markdown
## Key insight
<One claim, one or two sentences. It must be something the pages jointly
support, not a restatement of the topic's definition.>

## Why it holds
<A short chain of 3–5 supporting points, each citing the page it comes from,
in the order they build the claim.>

## Where it strains
<The strongest counter-evidence or exception in the read set, cited, or
"none found in the read set".>
```
Commit to one claim. If the pages support two equally, pick the one with the broader citation chain and name the other in one line under **Where it strains**.

**Filing.** The normal trivial-answer gate applies. Write to `pages/syntheses/<topic-slug>-key-insight.md` with `subtype: key-insight`.

## Format: table

`--format table` renders the answer as one Markdown table instead of prose.
- **Plain question:** choose columns that fit the question, usually items × attributes for a comparison. Every cell that states a fact cites a `[[wikilink]]`, either in the cell or in a `Source` column.
- **With a template:** keep the template's headings and render the body as a table: gaps as gap | evidence | next move, debate as claim | Position A | Position B, insight as point | evidence | page.
- Add one or two prose lines above the table for the takeaway and below it for caveats (low confidence, stale pages, contradictions). Don't add more prose than that.

Filing is unchanged. The filed page holds the table, and its frontmatter gains no extra field.

## Filing details (all templates)

Use the synthesis template from AGENTS.md and add `subtype: <gap-report | debate | key-insight>` after `type: synthesis`.

**Category:** Read `<wiki>/CATEGORIES.md` and pick `category:` by the answer's subject. Don't copy it from neighboring syntheses or from the pages read. For a debate or key insight, the subject is its topic. A gap report spans the wiki, so its subject is the wiki itself: use the category that covers knowledge management or the LLM-wiki method if the list has one, and otherwise the category of the top-ranked gap.

Then follow the playbook's step 4a exactly (index, commit, log), with the template's slug in place of the question slug.
