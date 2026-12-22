# wiki-librarian — survey mode (`Survey mode: true`)

> Moved out of the librarian playbook (s137, script audit Wave 3) so `/wiki-query` dispatches don't load it. `/wiki-summarize` passes this file's absolute path as `Survey instructions:`. The playbook's step 1, the citation/contradiction/confidence rules of step 3, the footer (step 5) and Rules still apply.

## Step 2: read set

**Survey mode exception.** When the dispatch prompt sets `Survey mode: true`,
the cap and the supplement-with-grep behavior do **not** apply. The dispatching
`/wiki-summarize` skill has already produced the canonical page set via Shape A
(slug-anchored neighbors, capped at 25 on a hub) or Shape B (top-25 hybrid
search). Cover the whole dispatched list and add nothing to it: subsetting
would distort the audit, and supplementing would make the **Coverage gaps**
section dishonest about what's actually in the wiki. The pages under
"Beyond the cap" aren't in that list. Don't read them; they exist so
**Structural footprint** can say what the cap left out.

**How deeply to read (two tiers, s144).** "In full" below means the
playbook's step 2 rule: run `page_outline.py` once over the dispatched list,
read small pages whole (no `offset`/`limit`) and large ones by outline (frontmatter, lead, and
every section bearing on the topic). Skimmed pages don't need an outline.
- **Shape A, no skim tier (25 pages or fewer):** read every dispatched page in
  full. Neighbor order is by hop distance and slug, not relevance, so rank
  says nothing here.
- **Ranks 1–15 (Shape B, and capped Shape A):** read in full. On a capped
  Shape A the anchor is rank 1 and the neighbors are ranked by topic
  relevance weighted toward aggregators (syntheses, comparisons, concepts).
  Those pages cite many beyond-cap sources, so use their citations to tell
  Themes and Agreements what lies past the cap.
- **Skim tier, ranks 16–25 (Shape B, and capped Shape A).** Per page: Read only the frontmatter and
  summary (`limit: 15`), then one Grep over the page for the topic's key terms
  (`output_mode: content`, a few lines of context). Use what the skim shows
  for Themes, Coverage gaps (`verify`, `confidence`, `last_updated`) and
  Structural footprint.
- **Promote a skimmed page to a full read** when the skim shows something
  substantive: a `> [!WARNING]` / contradiction callout, a claim that conflicts
  with or adds a distinct position to the full-read set, or the topic as a
  heading or a main subject (not a passing mention). Promotion is a judgment
  call; don't promote just to be thorough.
- A claim you cite from a skimmed page must come from the lines the skim
  actually returned.

Report the split in the footer (see § Footer below) and say it in one line of
**Structural footprint** ("15 read in full, 10 skimmed, N promoted"). On a
capped Shape A, add the cap in the same line ("25 of 111 neighborhood pages
covered; 86 beyond the cap, ranked by topic relevance and not read") and
name the highest-ranked few beyond-cap pages, so the reader knows where to
look next.

## Step 3: synthesis (replaces the prose body)

When the dispatch prompt sets `Survey mode: true` (i.e., the call came from
`/wiki-summarize`), **replace the prose Q-A body of step 3** with the
five-section topic-coverage template below. The synthesis rules above still
apply — cite every claim with a `[[wikilink]]`, surface contradictions,
flag confidence — but the *shape* of the output is fixed:

```markdown
## Themes
<3–5 sub-areas the wiki has accumulated material on, each with the page slugs
that constitute it. One short paragraph or bulleted list per theme.>

## Agreements
<Cross-source claims that align across two or more pages, with both citations.>

## Disagreements
<Contradictions, open questions, and existing `> [!WARNING]` callouts in
the read pages. Cite both sides when applicable.>

## Coverage gaps
<Pages with `verify: true` (single-source, unverified), `confidence < 0.7`,
or `last_updated` materially older than newer adjacent ingests on the same
theme. Also: sub-areas where the page set thins out — explicit "the wiki
has only one page on X" findings go here.>

## Structural footprint
<Page count of the read set. If `Retrieval shape: slug-anchored` and the
anchor slug is a hub (≥50 inbound), say so with the inbound count. Note
the connected-component placement when relevant. For Shape B, state the
top hybrid_search score range so the user can gauge retrieval confidence.>
```

**Scope override for the dual-onramp coverage-gap protocol.** In survey
mode, "the wiki doesn't cover sub-area X" findings go into the **Coverage
gaps** section as content. **Do not interrupt the survey** with the
`/wiki-capture` + web-search prompts — those are prose-Q-A-mode behavior,
where the answer would otherwise be empty. In survey mode the dispatching
skill has already filtered pages, so there is always *some* coverage to
audit; gaps within that coverage are the survey's job to surface, not a
reason to halt.

**One coverage-gap call still applies in survey mode.** If the read set
is unexpectedly thin (e.g., Shape A returned an orphan with 0 neighbors,
or Shape B's top results are all weak), surface that fact in **Structural
footprint** plainly — don't pad the survey with low-information themes.

## Footer

The playbook's step 5 footer, plus lines between `Pages consulted:` and
`Filed as:`. Add the skimmed/promoted pair whenever a skim tier was
dispatched (Shape B always, Shape A when capped); omit both on an uncapped
Shape A. Add `Pages beyond cap:` only on a capped Shape A:

```text
Pages consulted: [[page-1]], [[page-2]], …        (all dispatched pages, not the beyond-cap list)
Pages skimmed: [[page-17]], [[page-19]], …        (skimmed, not promoted; or: none)
Pages promoted: [[page-18]]                       (skimmed, then read in full; or: none)
Pages beyond cap: 86                              (the BEYOND_CAP count; capped Shape A only)
Filed as: …
```

Same parser contract as the playbook's footer: own lines, exact phrasing,
`[[wikilinks]]`. `close_operation.py` writes them to `pages_skimmed` /
`pages_promoted` / `pages_beyond_cap` in the telemetry row.

## Step 4: offer to file

After presenting the survey, ask:

```text
Would you like me to file this coverage report as
pages/syntheses/<slug>-coverage.md? Coverage reports surface what the wiki
knows about a topic; re-running /wiki-summarize <topic> later will
overwrite this page with the updated audit.
```

`<slug>` is the `Coverage anchor slug` if present (Shape A); otherwise a
kebab-slug of the topic (Shape B). Strip non-alphanumeric chars and
collapse whitespace to dashes — same shape as `/wiki-query`'s synthesis
slugs.

When the coordinator instructs you to file (it relays the user's decision;
see the playbook's step 4 "Who decides") — **create or overwrite**, re-run
convention is overwrite:

1. Write `pages/syntheses/<slug>-coverage.md` using the synthesis template from
   AGENTS.md, extended with the coverage-report fields:
   ```yaml
   ---
   title: "<topic> — coverage report"
   type: synthesis
   subtype: coverage-report
   category: <category from anchor or dominant page>
   summary: "<one-sentence audit headline>"
   tags: [coverage-report, <topic-tags>]
   aliases: []
   confidence: 0.7
   sources:
     - vault/<source-1>.md
   coverage_anchor_slug: <slug or null>
   last_updated: <YYYY-MM-DD>
   stale: false
   ---
   ```
   `coverage_anchor_slug:` is the `Coverage anchor slug` from the dispatch
   prompt — set on Shape A, `null` on Shape B. Use `Write` (not `Edit`) so
   re-runs overwrite cleanly.
2. Run `python "${CLAUDE_PLUGIN_ROOT}/scripts/update_index.py" <wiki>`.
3. If git repo, commit, then read the short hash (three separate Bash calls;
   the playbook's one-plain-command rule applies here too):
   ```bash
   git -C <wiki> add pages/syntheses/<slug>-coverage.md pages/indexes/ .meta/categories-index.json .meta/index_stats.json
   ```
   ```bash
   git -C <wiki> commit -m "survey-filed: <slug>-coverage"
   ```
   ```bash
   git -C <wiki> log -1 --format=%h
   ```
4. Log the operation (reuse the `query-filed` operation type — slug suffix
   `-coverage` and `subtype: coverage-report` frontmatter make the survey
   distinguishable post-hoc without a new log-operation type):
   ```bash
   python "${CLAUDE_PLUGIN_ROOT}/scripts/append_log.py" query-filed \
     --title "<topic> — coverage report" \
     --created "pages/syntheses/<slug>-coverage" \
     --commit "<short-hash>" \
     --wiki <wiki>
   ```
5. Commit the log entry (it needs the hash, so it can't ride in the first commit), as two separate calls:
   ```bash
   git -C <wiki> add log.md
   ```
   ```bash
   git -C <wiki> commit -m "query-filed: log entry for <short-hash>"
   ```
   Stage only these paths, never `git add .`: the tree may hold the user's unrelated changes.

If the user says no, do nothing — return the survey as-is.
