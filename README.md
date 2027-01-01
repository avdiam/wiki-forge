# Wiki Forge

Turn your AI agent into a knowledge compiler. Instead of asking the same
questions and re-reading the same documents every session, feed sources once
and let the LLM build a persistent, cross-referenced wiki that compounds
over time.

> A Claude Code plugin (`wiki-forge`). The helper scripts also run standalone
> from the command line.

## The problem this solves

Every time you paste an article into an LLM chat, it reads it, gives you an
answer, and forgets everything when the session ends. Next week you paste a
related article — the LLM has no memory of the first one. No cross-references,
no contradiction detection, no accumulated understanding.

RAG (Retrieval-Augmented Generation) partially solves this by searching raw
documents at query time. But it re-derives answers from scratch every time,
loses the synthesis between sources, and can't flag when two papers disagree.

**The wiki approach is different.** Sources are read once and compiled into
structured pages — concepts, entities, comparisons — with cross-references,
confidence levels, and contradiction tracking. When you query, the LLM reads
a pre-compiled knowledge base, not raw documents. The result: faster answers,
lower token cost, zero hallucination about what your sources actually say.

> *"The wiki is think-once-retrieve-many. RAG is retrieve-then-think-every-time."*

## How it works

```
You drop a paper into vault/
    │
    ▼
/wiki-ingest processes it
    │  Extracts concepts, entities, claims
    │  Cross-references with existing pages
    │  Flags contradictions with older sources
    │  Waits for your approval before writing (unless you pass --auto)
    ▼
Wiki pages are created/updated
    │  sources/   — what each source says
    │  concepts/  — ideas compiled from multiple sources
    │  entities/  — people, tools, orgs
    │  comparisons/ — X vs Y side-by-side
    │  syntheses/ — saved query answers
    ▼
/wiki-query answers from compiled knowledge
    │  Cites every claim with [[wikilinks]]
    │  Surfaces contradictions between sources
    │  Flags low-confidence or stale pages
    ▼
Knowledge compounds. Every new source makes every future query better.
```

## What you can build with it

- **Research tracker** — Feed 100 papers on a topic. Query across all of them
  with citations. See where authors disagree.
- **Project brain** — Drop in architecture decisions, bug postmortems, library
  docs, product specs. The AI remembers *why* you chose PostgreSQL six months ago.
- **Course companion** — Ingest lecture notes and readings. The wiki builds
  a personalized textbook that connects concepts across sessions.
- **Competitive analysis** — Track competitors across news articles, earnings
  calls, product launches. The wiki maintains entity pages that update as new
  sources arrive.
- **Book companion** — Track characters, themes, plot threads across chapters.

Works for any domain — AI research, cooking, law, RPG campaigns. See
[Customize your wiki](#customize-your-wiki).

## Quick start

### 1. Install (one-time)

```bash
claude plugin marketplace add avdiam/wiki-forge
claude plugin install wiki-forge@wiki-forge
```

Restart Claude Code. On the first session start the plugin installs its
optional semantic-search packages (numpy, onnxruntime, tokenizers, ~100MB) into
its own data folder, not your Python environment. Without them search falls
back to keyword (BM25) mode.

Commands are the skill names: `/wiki-init`, `/wiki-ingest`, `/wiki-query`, …
If another plugin uses the same name, call the namespaced form
(`/wiki-forge:wiki-init`).

> **Plugin install only.** Skills dispatch their subagents as `wiki-forge:<agent>`
> and call helper scripts via `${CLAUDE_PLUGIN_ROOT}`. Both resolve only when
> wiki-forge is loaded as a plugin, so a manual copy into `~/.claude/skills/` +
> `~/.claude/agents/` is not supported. To work on the plugin itself, clone the
> repo and run `claude --plugin-dir ./wiki-forge`.

### 2. Bootstrap a wiki in any project

```bash
/wiki-init                    # asks topic + base profile
/wiki-init --domain ai-tech   # preselect the base profile
```

This creates `wiki/` and `vault/`, asks what the wiki is about and which base
profile fits (`generic` or `ai-tech`), installs the schema files for that
profile, drafts seed categories, records your trusted sources and writing
preferences, and optionally downloads the semantic-search model and sets up git.
It never writes over an existing wiki.

### 3. Feed it sources

```bash
# Capture from URL (fetches, normalizes, ingests)
/wiki-capture https://example.com/interesting-article

# Or drop files into vault/ manually, then ingest
/wiki-ingest vault/2026-04-15-paper.md
/wiki-ingest all new
```

The ingestor presents 3-5 key takeaways and waits for your go-ahead
before touching any pages. If a source contradicts >5 existing pages,
it halts and asks you to discuss — that's paradigm-shifting material.

To skip the wait, add `--auto`:

```bash
/wiki-ingest vault/2026-04-15-paper.md --auto
/wiki-ingest all new --auto                            # up to 10 sources per run
/wiki-capture https://example.com/article --auto       # capture and ingest
```

Each gate then takes its recommended choice. New single-source pages are marked
`verify: true`, and new categories, renames and existing contradictions are left
for you. A source that contradicts more than 5 pages, or seems to contain a
credential, is set aside unwritten. The run ends with a list of what needs your
attention, and `git log --grep="Approval: auto"` finds every auto ingest.

### 4. Query the compiled knowledge

```bash
/wiki-query What do we know about prompt caching techniques?
/wiki-query --template gaps     # also: debate [topic], insight <topic>; add --format table for a cited table
```

Every claim in the answer cites a wiki page via `[[wikilink]]`. If two
sources disagree, the answer says so. Substantive answers can be saved
as permanent synthesis pages that future queries will find.

### 5. Maintain quality

```bash
/wiki-lint
```

Three-pass health check: mechanical (orphans, broken links, stale pages,
graph topology) + semantic (unacknowledged contradictions, category drift)
+ a prioritized report with fix offers.

## Customize your wiki

Everything below is per wiki and survives plugin updates.

**Base profile and templates.** `/wiki-init` asks for a base profile. `generic`
installs domain-neutral schema files and an empty category list for you to fill;
`ai-tech` installs AI examples and a ready AI taxonomy
(`skills/wiki-init/templates/profiles/ai-tech/`).

**Categories.** `wiki/CATEGORIES.md` is the enumerated, lint-enforced taxonomy.
`/wiki-init` drafts the seed list; afterwards new categories are proposed at
the ingest approval gate and added only with your approval (see the file's
"Adding a new category" section).

**Writing preferences.** House style (spelling, tone, person, date and number
format) lives in `wiki/AGENTS.md` § Writing preferences. Every page-writing
agent reads it.

**Domain profile.** Source-credibility tiers, paywalled hosts, the people
category and the promotional-signal patterns come from
`wiki/.meta/domain-config.json`. It names a shipped base (`profiles/generic.json`
or `profiles/ai-tech.json`) and records only your additions and removals, so
plugin updates never overwrite your decisions:

```bash
python <plugin>/scripts/domain_config.py show --wiki wiki    # effective lists
python <plugin>/scripts/domain_config.py add  --wiki wiki credibility_tier_1 example-journal.org
python <plugin>/scripts/domain_config.py add  --wiki wiki promo_patterns 'jetzt anmelden'
```

`promo_patterns` are the regexes the ingest pre-screen counts as promotional
signals. The shipped list is English plus recurring prices in common
currencies; a wiki in another language adds its own phrases. A wiki without
the file uses `generic`.

**Lint thresholds.** Staleness windows are `stale_days` / `stale_source_days`
in `wiki/.meta/lint-config.json` (defaults 90 / 180). Age alone never flags a
page: `stale` needs a source ingested after the page's last edit that links to
it (`stale_days` is the grace window), and `stale_source` counts only sources
with a fetchable URL that are due a `check_source_freshness.py` poll.

**Change it later.** `/wiki-init --reconfigure` redoes the domain profile and
the writing preferences of an existing wiki, and touches nothing else.

## Directory structure

After `/wiki-init`, your project looks like this:

```
project/
├── vault/                      ← YOU own this. Drop sources here.
│   └── 2026-04-15-article.md      Immutable. The LLM never writes here.
│
└── wiki/                       ← THE LLM owns this. Read freely, edit carefully.
    ├── AGENTS.md                  Schema: rules, frontmatter, page templates, writing preferences
    ├── CLAUDE.md                  One-line @AGENTS.md pointer (Claude Code auto-load)
    ├── CATEGORIES.md              The category taxonomy (lint-enforced)
    ├── SCHEMA_CHANGELOG.md        Schema-version history
    ├── README.md                  Human orientation
    ├── WORKFLOWS.md               Manual playbook for tools without skills
    ├── log.md                     Append-only operation log
    ├── overview.md                Big-picture synthesis (refreshed every 10 ingests)
    ├── pages/
    │   ├── sources/                 One summary per vault file
    │   ├── concepts/                Ideas compiled from multiple sources
    │   ├── entities/                People, tools, orgs, products
    │   ├── comparisons/             X vs Y side-by-side
    │   ├── syntheses/               Saved query answers
    │   └── indexes/                 Split index files (auto-generated)
    └── .meta/                     Domain profile, telemetry, search cache
```

Helper scripts are not copied into the project; they run from the plugin.

## Architecture

Skills run in the main session; heavy work goes to four subagents. Every write
waits for your approval first, except an ingest you start with `--auto`.

| Command | What it does | Subagent |
| --- | --- | --- |
| `/wiki-init` | Bootstrap wiki + vault, domain profile, writing preferences | — |
| `/wiki-capture` | Save a URL, file or paste to `vault/` as markdown | — |
| `/wiki-triage` | Pre-screen the vault backlog, propose ingest batches | — |
| `/wiki-ingest` | Compile a vault source into wiki pages | `wiki-ingestor` (Opus) |
| `/wiki-query` | Answer from compiled knowledge, with citations; offers to crystallize a saved answer that adds new facts | `wiki-librarian` (Sonnet) on large wikis |
| `/wiki-ask` | Route a plain-English question to the right read skill | — |
| `/wiki-summarize` | Five-section topic-coverage report | `wiki-librarian` |
| `/wiki-graph` | Path / neighbor / subgraph queries over wikilinks | — (script) |
| `/wiki-trace` | Trace a claim to the exact source passage | — (script) |
| `/wiki-crystallize` | Merge a saved answer's facts back into concept and entity pages, or propose a new page | — |
| `/wiki-corroborate` | Find primary sources for pages flagged `verify` | — |
| `/wiki-resolve-contradictions` | Find adjudicating sources for contradicting pages | — |
| `/wiki-lint` | Three-pass health check | `wiki-linter` (Opus) |
| `/wiki-overview` | Refresh `overview.md` | `wiki-curator` (Opus) |
| `/wiki-stub` | Create a placeholder page for a slug | — |
| `/wiki-retract` | Retract a discredited source and cascade the change | — |
| `/wiki-scale-audit` | Periodic check for authoring-side scaling problems | — |
| `/wiki-log` | View operation history | — (script) |

**Key cost optimizations:**
- Small wikis (index under ~6,000 tokens) answer queries inline, with no subagent
- The query skill runs search in the main session, then passes pre-filtered
  results to the librarian; it never reads the full index
- Large pages are read by section from an outline, not in full
- Split indices mean agents only read the sub-index they need

## Search

The wiki scales from 5 pages to 5000+ through conditional search:

| Wiki size | What happens on `/wiki-query` |
| --- | --- |
| **Small** (index < ~6,000 tokens) | LLM reads the sub-indices directly. No search overhead. |
| **Up to ~2000 pages** | BM25 keyword search + ONNX semantic embeddings + RRF fusion. ~100ms. |
| **2000+ pages** | Same + optional zvec ANN index for sub-millisecond lookup. |

Search features:
- **Stopword removal** — "what is the role of attention" matches on "role" and "attention", not "what", "is", "the"
- **Tags + aliases in index entries** — pages are discoverable by alternate vocabulary
- **Snippets** — search results include 220-char context excerpts
- **Fallback** — if search scores are low, the librarian reads the sub-index manually
- **Graceful degradation** — no ONNX? BM25-only. No zvec? Brute-force cosine. No deps at all? LLM reads the index.

## Helper scripts

Pure stdlib Python (except search deps). Shipped in the plugin's `scripts/` directory (`${CLAUDE_PLUGIN_ROOT}/scripts/`), not copied into the project:

| Script | Purpose |
| --- | --- |
| `frontmatter.py` | Shared YAML frontmatter parser (imported by other scripts) |
| `update_index.py` | Regenerates split index files + `.meta/index_stats.json` |
| `append_log.py` | Structured log entries with contradiction counts |
| `lint_wiki.py` | Mechanical checks: orphans, broken links, stale, confidence, drift, broken sources |
| `graph_analyzer.py` | Wikilink topology: hubs, sinks, orphans, connected components |
| `hybrid_search.py` | BM25 + ONNX semantic + RRF fusion over each page's title (weighted ×2), summary, tags, aliases and opening body; embeddings cached by mtime + text hash |
| `run_eval.py` | Retrieval eval: replays `.eval/benchmark.jsonl` (labeled questions) through `hybrid_search.py`, scores recall@5 / MRR, appends `.meta/eval_log.jsonl`, flags a ≥ 10-point drop; chained from `/wiki-lint` |
| `ingest_source.py` | Source pre-processing: title extraction, word count, merge detection |
| `ingest_preflight.py` | All `/wiki-ingest` pre-flight checks in one call: exclusion rule, filename normalization, brief, hash dedup, pre-screen, secret scan, model pick, triage lookup |
| `ingest_commit.py` | The ingestor's write-phase close in one call: structural gate (an ingest that adds broken links, orphans or one-way contradictions is not committed; `--rollback` restores the pages), index regen, explicit-path commit with Created/Updated derived from git, log entry, verify/contradiction telemetry backfills, mechanical lint |
| `fm_edit.py` | Line-preserving frontmatter edits across pages: add source, touch, confidence, tags/aliases, symmetric `contradicts:` edges, verify-clearing |
| `page_outline.py` | Line ranges and sizes of the frontmatter and H2 sections of pages ≥ 20K chars, so `/wiki-ingest`, the ingestor and the librarian read only the sections they need |
| `query_template_signals.py` | Ranked signal brief for `/wiki-query --template gaps` (heavily linked thin pages, thin categories, weak past queries) and `--template debate` (typed `contradicts:` pairs, contradiction-callout pages) |
| `classify_candidates.py` | `/wiki-corroborate` + `/wiki-resolve-contradictions` per-item close: credibility-tier classify, filter, ordered block with already-cited marks, coverage gate, telemetry row; `close` stamps the batch's transcript cost |
| `close_operation.py` | Closes every operation: parses the agent's report + `<usage>`, appends the telemetry row, commits it separately (never an amend), ticks the triage checkbox |
| `parse_agent_usage.py` | Parses Agent `<usage>` blocks; enriches token counts, model and duration from the subagent transcript |
| `setup_search.py` | Downloads ONNX model + tokenizer from HuggingFace |

All scripts work standalone from the command line — no AI tool required.

## Multi-tool compatibility

The schema lives in `AGENTS.md`, with `CLAUDE.md` as a one-line pointer to it:
- **Claude Code** — full support. Reads `CLAUDE.md`, runs skills, dispatches subagents.
- **Codex CLI, Cursor, Gemini CLI, OpenCode** — schema-aware. These tools
  auto-load `AGENTS.md` and can read/understand the wiki structure, but
  the operational workflows (skills, subagent dispatch) are Claude Code-specific.
  Manual wiki edits following the schema will work with any tool.

## Requirements

**Core (zero external deps):**
- Python 3.9+ (semantic search needs 3.11+; on older versions search stays keyword-only)
- Git (recommended — agents commit after every operation)

**Semantic search (optional):** the packages (numpy, onnxruntime, tokenizers,
~100MB) install automatically on the first session start, into the plugin's
data folder. The per-wiki model (~30MB) downloads during `/wiki-init`, or later:

```bash
python ${CLAUDE_PLUGIN_ROOT}/scripts/setup_search.py --wiki wiki
```

**Fast ANN search (optional, +45MB — for large wikis):**
```bash
pip install zvec
```

**Reading experience (optional):**
- [Obsidian](https://obsidian.md) — graph view, `[[wikilink]]` resolution,
  live preview. The wiki is plain markdown and works anywhere, but Obsidian
  makes the cross-references visual.

## Best practices

1. **Start small.** Feed 5-10 high-quality sources first. Let the wiki
   establish its taxonomy before scaling up. Batch-dumping hundreds of files
   on day one produces shallow, poorly cross-referenced pages.

2. **Git is your safety net.** The agents commit after every operation. If
   an ingest goes wrong, `git diff` shows exactly what changed and `git revert`
   fixes it.

3. **Tags and aliases matter.** Every page should have 3-8 tags and all its
   acronyms/alternate names as aliases. These appear in the index and directly
   affect search quality. A page that can't be found is a page that doesn't exist.

4. **Let knowledge compound.** The power is in cross-referencing. A concept
   page that synthesizes evidence from 15 sources is worth more than 15
   individual summaries. The ingestor is designed to *edit many, create few*.

5. **Run `/wiki-lint` after batch ingests.** It catches orphans, broken links,
   contradictions, and structural problems that individual ingests can miss.

## Credits

Based on synthesis from:
- [Andrej Karpathy's original `llm-wiki.md` gist](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f) (concept)
- [Balu Kosuri's hands-on implementation](https://medium.com/@k.balu124/i-used-karpathys-llm-wiki-to-build-a-knowledge-base-that-maintains-itself-with-ai-df968e4f5ea0) (repo + workflow)
- ["Andrej Karpathy Stopped Using AI to Write Code"](https://medium.com/neuralnotions/andrej-karpathy-stopped-using-ai-to-write-code-hes-using-it-to-build-a-second-brain-instead-cddceadc5df5) (architecture details)
- [Reza Rezvani's production Claude Code skill](https://github.com/alirezarezvani/claude-skills) (subagents, scripts, schema)
