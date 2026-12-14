---
name: wiki-init
description: Bootstrap a new LLM Wiki vault in the current directory. Creates the wiki/ and vault/ folder structure, installs the schema files from per-profile templates (generic: domain-neutral; ai-tech: AI examples and taxonomy) with seed categories for the domain in CATEGORIES.md, writes the domain profile (.meta/domain-config.json: base profile, trusted sources, people category) and the writing preferences from a short interview, seeds pages/indexes/log/overview, optionally sets up semantic search, and optionally sets up git. Helper scripts and subagents ship with the wiki-forge plugin and are NOT copied into the project (pure-consumption model). Refuses an existing wiki; `/wiki-init --reconfigure` redoes only its domain profile and writing preferences. Use when the user runs /wiki-init or asks to "set up a new wiki", "start an LLM wiki", or "create a knowledge base" in a project.
disable-model-invocation: true
---

# wiki-init

Bootstrap a new LLM Wiki in the current working directory.

## Workflow

### 0. Pre-flight checks

Before creating any files, verify that required tools are available.

**Python (required):**

Run via Bash: `python3 --version || python --version`

- If Python is found and version >= 3.9: continue.
- If Python is missing or version < 3.9: **STOP.** Tell the user:

  > "Wiki Forge requires Python 3.9+. Install it for your platform:
  > - **macOS:** `brew install python`
  > - **Ubuntu/Debian:** `sudo apt install python3`
  > - **Windows:** `winget install Python.Python.3.13` or download from https://python.org/downloads/
  > - **Other:** check your package manager for `python3`"

  Do not proceed until Python is available. If the user encounters errors
  during installation or has an uncommon OS/package manager, use WebSearch
  to find current OS-specific installation instructions and present them.

**Python interpreter identity check (Windows-specific footgun):**

If both `python3` and `python` commands resolve, verify they point at the
same interpreter. On Windows, `python3` often maps to the Microsoft Store
stub while `python` maps to a separately-installed runtime — both pass
the `>= 3.9` check, but `setup_search.py` installs packages via
`sys.executable`, so packages land under whichever command invoked it.
Later calls using the other command then fail with `ImportError`.

Run via Bash:

```bash
python3 -c "import sys; print(sys.executable)" 2>/dev/null
python  -c "import sys; print(sys.executable)" 2>/dev/null
```

- If only one command resolves: skip this check — there's no ambiguity.
- If both resolve to the **same** path: continue silently.
- If both resolve to **different** paths: **WARN** the user:

  > "Your `python3` and `python` commands resolve to different interpreters:
  > - `python3` → `<path-A>`
  > - `python`  → `<path-B>`
  >
  > `setup_search.py` installs packages under whichever command invokes
  > it — if you later call scripts via the other command, imports will
  > fail. Pick one and use it consistently throughout the wiki's lifetime."

  Ask: "Which command would you like me to use going forward — `python3`
  or `python`?" Record the choice and use it in every subsequent Bash
  invocation this session. Include it in the final report at step 8 so
  the user can reproduce it later.

**Git (recommended):**

Run via Bash: `git --version`

- If Git is found: continue (note the version for the report).
- If Git is missing: **WARN** (do not stop). Tell the user:

  > "Git is strongly recommended — the wiki agents commit after every
  > operation, giving you a full audit trail and easy rollback with
  > `git diff` and `git revert`.
  > - **macOS:** `brew install git`
  > - **Ubuntu/Debian:** `sudo apt install git`
  > - **Windows:** `winget install Git.Git` or download from https://git-scm.com/
  > - **Other:** check your package manager for `git`"

  Ask: "Continue without git?" If the user says yes, proceed but note
  that all git-related steps (init, commits) will be skipped throughout
  the wiki lifecycle. If the user encounters install issues, use
  WebSearch to find current instructions.

**Git identity (required when using git):**

If Git is available and the user intends to use it, also verify commit
identity is configured. Without `user.name` and `user.email`, the first
commit in step 7 fails with *"Please tell me who you are"*.

Run via Bash:

```bash
git config user.name
git config user.email
```

- If both print values: continue.
- If either is missing: **STOP** before step 7. Tell the user:

  > "Git is installed but commit identity is not configured. Run:
  > - `git config --global user.name \"Your Name\"`
  > - `git config --global user.email \"you@example.com\"`
  >
  > (Or configure locally inside the wiki after init if you prefer
  > per-repo identity.) Once set, we can continue — or say the word and
  > I'll proceed without git tracking (step 7 will be skipped)."

  Wait for the user to configure or opt out before proceeding.

### 1. Determine location and mode

**Invocation flags** (read from the user's `/wiki-init` arguments):

- `--domain <profile>`: preselect the shipped base profile in step 3
  (`generic` or `ai-tech`; list them with `domain_config.py profiles`).
- `--reconfigure`: redo only the domain profile and the writing preferences
  of an **existing** wiki. Skip straight to § Reconfigure mode below.

Location:

- Default: `wiki/` in the current working directory
- If the user specifies a different path, use that
- **Existing wiki** (the folder holds a `CLAUDE.md`, or any `.md` under
  `pages/`): **refuse.** `/wiki-init` never writes over a wiki's content and
  offers no reset or wipe. Tell the user:

  > "`<path>` already holds a wiki. To change its domain profile or writing
  > preferences, run `/wiki-init --reconfigure`. To start over, pick a new
  > folder (or remove this one yourself; git keeps its history)."

- Folder exists, non-empty, but not a wiki: STOP and ask for a different
  name. Don't merge into it.

A new wiki starts with **empty content and empty telemetry**: the only file
`/wiki-init` writes under `.meta/` is `domain-config.json` (step 3b). Never
copy pages, logs or `.meta/*.jsonl` rows from another wiki.

### 2. Create directory structure

- `wiki/`
- `vault/`
- `wiki/pages/sources/`
- `wiki/pages/concepts/`
- `wiki/pages/entities/`
- `wiki/pages/comparisons/`
- `wiki/pages/syntheses/`
- `wiki/pages/indexes/`
- `wiki/.meta/`

(No `wiki/.scripts/` — helper scripts ship with the wiki-forge plugin and run from `${CLAUDE_PLUGIN_ROOT}/scripts/`, not from inside the project.)

### 3. Choose the domain and install the schema

The schema is six files: `CLAUDE.md` (one-line `@AGENTS.md` pointer, Claude Code's auto-load anchor), `AGENTS.md` (operational rules, frontmatter schema, page templates), `README.md` (human orientation), `WORKFLOWS.md` (manual-execution playbook for non-Claude-Code AI platforms), `CATEGORIES.md` (the category taxonomy) and `SCHEMA_CHANGELOG.md` (schema-version history; lint checks it against the `AGENTS.md` banner). The templates are per profile: `templates/` holds domain-neutral files, and `templates/profiles/<profile>/` holds a profile's own versions where it has them (`ai-tech` ships its AI examples and AI taxonomy).

1. **Ask the topic and the base profile in one message, topic first.** Skip what the user already gave (a stated topic; `--domain` fixes the base). **Wait for the answer** before installing anything: the base decides which templates go in.
   - *Topic:* "What kind of knowledge base are you building? (e.g., AI Research, Cooking, Law, RPG Campaign)"
   - *Base profile:* `generic` (domain-neutral: standards bodies, major news, low-signal hosts) or `ai-tech` (AI, LLMs, agents, developer tooling; installs an AI taxonomy). Default rule to state in the question: `ai-tech` if the topic is AI, machine learning or developer tooling, else `generic`. If the topic is already known, recommend one by that rule.
2. The base is also the domain profile's base in step 3b; step 3b reuses the topic for the domain slug and description and asks neither again.
3. **Install** the six files in one call (it picks each file's profile version, fills the changelog date, and refuses to overwrite):

   ```bash
   python "${CLAUDE_PLUGIN_ROOT}/scripts/domain_config.py" templates --wiki <wiki-root> --base <profile>
   ```

   Exit 2 prints `{"error": …}` (unknown profile, a schema file already present).
4. **Seed the categories** in `wiki/CATEGORIES.md` (the bullets between `## Authoritative category list` and the next `##` header):
   - **`ai-tech`:** the AI taxonomy is installed, with `ai-practitioners` as its people category. Show the slugs and ask whether to keep them (the default) or adjust; Edit only what the user changes.
   - **`generic`:** the list holds only `people` and a `general` placeholder. Generate 5–7 seed categories for the user's domain (kebab-case slugs plus one-line descriptions) and replace the `general` bullet with them.
   - **Keep exactly one people category**, the type-axis category every person page goes in (`people` or `ai-practitioners` as installed; the user may rename it in step 3b). Step 3b records its slug as the profile's `person_category`.
   - **Preserve the parser-compatible format exactly:** `` - `<slug>` — <description> ``. `lint_wiki.py`'s `load_authoritative_categories` parses this section at runtime; any deviation from the heading or bullet shape breaks category enforcement.

**IDE pointer files:**

- Add a prompt:
  > "Generate IDE pointer files (`.cursorrules`, `.windsurfrules`) in the project root? These help tools like Cursor and Windsurf discover the wiki schema automatically."
- Only generate if the user says yes. These files should contain exactly:

  ```markdown
  # Wiki Forge
  See `wiki/AGENTS.md` for operational rules and page templates.
  See `wiki/CATEGORIES.md` for the authoritative category taxonomy.
  See `wiki/README.md` for human orientation and architecture.
  See `wiki/WORKFLOWS.md` for step-by-step manual operations.
  Helper scripts ship with the wiki-forge plugin — run them via the `/wiki-*` skills.
  ```

### 3b. Domain profile and writing preferences

The domain profile (`wiki/.meta/domain-config.json`) holds the source-credibility
tiers, paywalled hosts and people category that `/wiki-capture`,
`/wiki-corroborate` and `/wiki-resolve-contradictions` read. Without it the first
confirmed classifier addition stops on a missing profile, so init always writes
one.

**Ask in one message**, every item with its default so "defaults" is a valid
answer. Don't re-ask what step 3 already settled:

1. **Domain:** a kebab-case slug and a one-line description, derived from the
   step-3 answer (e.g. `home-cooking` / "Home cooking: techniques, recipes,
   equipment"). Show it for confirmation.
2. **Trusted sources (optional):** hosts the user considers authoritative
   (journals, official docs, reference sites). They seed the top credibility
   tier. Hosts, `*.tld` wildcards or `host/path` prefixes; URLs are fine (the
   script normalizes them).
3. **People category:** the slug of step 3's people category (`people`, or
   `ai-practitioners` on `ai-tech`). If the user renames it, rename the bullet
   in `wiki/CATEGORIES.md` too, so the two always match.
4. **Writing preferences:** show the defaults from the `## Writing preferences`
   section of `wiki/AGENTS.md` (US English, neutral tone, no first person, terse,
   ISO dates, exact numbers, em dashes allowed) and ask which to change.

**Write the profile** in one call (one `--trust` per host; omit it when none):

```bash
python "${CLAUDE_PLUGIN_ROOT}/scripts/domain_config.py" init --wiki <wiki-root> \
  --base <profile> --slug <domain-slug> --description "<one line>" \
  --person-category <slug> --trust <host> --trust <host>
```

Exit 2 prints `{"error": …}` (unknown profile, non-kebab slug, bad host):
fix the input and re-run. Then check the people category: it must appear as
a `` - `<slug>` — `` bullet under `## Authoritative category list` in
`wiki/CATEGORIES.md`; add or rename the bullet if not.

**Writing preferences:** for each changed preference, Edit the matching bullet
in `wiki/AGENTS.md` § Writing preferences (keep the `- **Label:** text` shape;
a new preference becomes a new bullet). Leave the section's intro paragraph
and unchanged bullets as they are. No changes → no edit.

### Reconfigure mode (`/wiki-init --reconfigure`)

For an existing wiki only; it touches nothing but the domain profile and the
writing preferences, never pages, indexes, logs or telemetry.

1. Confirm `<wiki-root>/CLAUDE.md` exists; if not, stop (run plain `/wiki-init`).
2. Show the current state: `python "${CLAUDE_PLUGIN_ROOT}/scripts/domain_config.py" show --wiki <wiki-root>`
   (base, domain, person category, list sizes; the wiki's own additions are in
   `.meta/domain-config.json`) and the current § Writing preferences bullets.
3. Ask the base profile (step 3) and the step-3b questions with the **current** values as defaults.
4. Apply only what changed:
   - Base, domain or person category changed: re-run `init` with the new
     values plus `--force --keep-classifier` (and `--trust` for any new hosts).
     Pass `--slug`, `--description` and `--person-category` even when unchanged:
     `init` writes them fresh and falls back to the base profile's values.
     `--keep-classifier` carries the wiki's existing add/remove layers over, so
     its confirmed decisions survive. Compare `show` before and after and
     report what changed. A base change swaps only the credibility lists: the
     installed schema files are the wiki's own and stay as they are, so say
     so if the new base's taxonomy would fit better (adopting it is a
     CATEGORIES.md schema change).
   - New trusted hosts only: `domain_config.py add --wiki <wiki-root> credibility_tier_1 <host>` per host.
   - Person category changed: it must already be a category in
     `wiki/CATEGORIES.md`. Adding or renaming a category is a schema change
     (CATEGORIES.md § Adding a new category), so don't do it here; tell the user.
   - Writing preferences: Edit the bullets as in step 3b.
5. Commit only the changed files (`.meta/domain-config.json`, `AGENTS.md`) with
   a message naming what changed, and stop. Skip steps 2–8 of the normal flow.

### 4. Helper scripts — provided by the plugin (nothing to install)

Under the wiki-forge plugin model, the ~45 helper scripts are **not** copied
into the project. They ship with the plugin and the `/wiki-*` skills invoke them
as `python "${CLAUDE_PLUGIN_ROOT}/scripts/<script>.py" <wiki-root> …`. Every
script takes the wiki root as an argument, so one plugin copy serves every wiki
on the machine — there is no `wiki/.scripts/` directory and no copy step.

This is the A1 "pure consumption" model from the Phase-1 collapse: one source of
truth for the machinery, zero mirror tax. The schema/content files (Step 3) and
navigation files (Step 6) are still written per-project because they are
per-wiki content — only the *machinery* (scripts, agents) lives in the plugin.

**Reserve Read+Write for files that get customized at install** — currently just `CATEGORIES.md` (seed categories, per Step 3). The other schema files — `CLAUDE.md`, `AGENTS.md`, `README.md`, `WORKFLOWS.md`, `SCHEMA_CHANGELOG.md` — install verbatim from the profile's templates (Step 3).

### 5. Optional: Semantic search setup

The Python **dependencies** (onnxruntime, tokenizers, numpy) are provisioned
automatically by the plugin's SessionStart hook (`hooks/hooks.json` →
`${CLAUDE_PLUGIN_ROOT}/scripts/install_deps.py`), isolated into `${CLAUDE_PLUGIN_DATA}/pylib`. This
step's job is therefore the **per-wiki ONNX model** (~30MB, downloaded into
`<wiki-root>/.meta/models/`) — a wiki-root-relative artifact the deps hook does
not handle.

First, check whether semantic search is fully configured (deps present AND model
downloaded). The `PYTHONPATH` prefix lets the check see the hook-provisioned
deps in `pylib`:

```bash
PYTHONPATH="${CLAUDE_PLUGIN_DATA}/pylib" python "${CLAUDE_PLUGIN_ROOT}/scripts/setup_search.py" --check
```

- If output is `installed`: skip this step entirely. Note "semantic search:
  already configured" in the final report.
- If output is `not installed`: tell the user:

  > "Semantic search enables hybrid keyword+meaning search for larger wikis
  > (~90+ pages). The Python deps are already installed with the plugin; this
  > downloads a ~30MB model. Small wikis work fine without it — the LLM reads
  > indices directly."

  Ask: "Download the semantic-search model now?"

  If yes: run
  `PYTHONPATH="${CLAUDE_PLUGIN_DATA}/pylib" python "${CLAUDE_PLUGIN_ROOT}/scripts/setup_search.py" --yes --wiki <wiki-root>`
  (`--yes` also re-installs the deps into the active env as a fallback, should
  the SessionStart hook not have run yet — e.g. first session with no network.)

  If the model download or a fallback install fails (network issues, pip
  errors), use WebSearch to look up current troubleshooting for the specific
  failure and present the results to the user.

  If no: skip. Note in the report that they can add it later by running
  `PYTHONPATH="${CLAUDE_PLUGIN_DATA}/pylib" python "${CLAUDE_PLUGIN_ROOT}/scripts/setup_search.py" --wiki <wiki-root>`.

Do NOT ask about `zvec` during init — it's only relevant for very large
wikis (2000+ pages). Mention it briefly in the final report as a future
option.

### 6. Seed the navigation files

**Find the navigation templates:** Run Glob for
`**/wiki-init/templates/index*.md`, `**/wiki-init/templates/log.md`,
and `**/wiki-init/templates/overview.md`. Read each file.

Write them to the wiki with these mappings:

- `index.md` → `wiki/pages/indexes/index.md` (master index TOC)
- `index-sources.md` → `wiki/pages/indexes/index-sources.md`
- `index-concepts.md` → `wiki/pages/indexes/index-concepts.md`
- `index-entities.md` → `wiki/pages/indexes/index-entities.md`
- `index-comparisons.md` → `wiki/pages/indexes/index-comparisons.md`
- `index-syntheses.md` → `wiki/pages/indexes/index-syntheses.md`
- `log.md` → `wiki/log.md`
- `overview.md` → `wiki/overview.md`

Replace any `<DATE>` placeholder with today's ISO date (YYYY-MM-DD), and any `<TIME>` placeholder with the current wall-clock time (HH:MM, 24-hour). The init entry in `log.md` must match the `YYYY-MM-DD HH:MM` format every subsequent `append_log.py` call uses — otherwise `/wiki-log --since <date>` filtering and any awk-based log parsing mis-sort the leading entry.

### 7. Git setup

Ask: "Initialize git tracking for the wiki? (recommended — the subagents
commit after every operation)"

- **Yes, parent is a git repo** → stage `wiki/` in the existing repo
- **Yes, parent is not a git repo** → `git init` inside `wiki/`
- **No** → skip (but note: no audit trail for operations)

### 8. Report and next steps

Tell the user:

- Where the wiki was created (full path)
- The commands now available: `/wiki-capture`, `/wiki-ingest`,
  `/wiki-query`, `/wiki-lint`, `/wiki-log`, `/wiki-overview`, `/wiki-triage`, `/wiki-retract`
- The four subagents installed: `wiki-ingestor`, `wiki-librarian`, `wiki-linter`, `wiki-curator`
- Pre-flight results: Python version, Git status (available or skipped)
- Whether semantic search is set up (and how to add it later if not)
- If semantic search is not installed, mention `zvec` as a future option:
  "For very large wikis (2000+ pages), you can also install `zvec` for
  fast approximate nearest-neighbor search: `pip install zvec`"
- Suggest: "Drop a source into `vault/` and run `/wiki-capture` or `/wiki-ingest`"
- Mention: "Edit `wiki/CATEGORIES.md` to adjust the seed categories for your domain — `lint_wiki.py` reads it at runtime, so changes take effect immediately"
- The domain profile: base, domain slug, people category, trusted hosts seeded,
  and any writing preferences changed from the defaults. Mention
  `/wiki-init --reconfigure` to change them later.
- Advise: "Start with 5–10 high-quality sources to let the wiki establish
  its taxonomy before scaling up. Batch-dumping hundreds of files on day one
  produces shallow, poorly cross-referenced pages. Let the knowledge compound."
- **Recommended permissions:** To avoid repeated approval prompts when the
  wiki scripts run, suggest adding the following to the project's
  `.claude/settings.local.json`:

  ```json
  {
    "permissions": {
      "allow": [
        "Bash(python:*)"
      ]
    }
  }
  ```

  Only suggest this — do not write the file without user approval.

## Rules

- Never write over an existing wiki: refuse, and point to `--reconfigure` (profile + writing preferences only). No reset or wipe option
- Always write `.meta/domain-config.json` (step 3b); a new wiki starts with no other `.meta/` content
- Always install the schema files with `domain_config.py templates` — `CLAUDE.md` + `AGENTS.md` + `README.md` + `WORKFLOWS.md` + `CATEGORIES.md` + `SCHEMA_CHANGELOG.md` collectively ARE the schema; none optional
- Helper scripts and subagents ship with the wiki-forge plugin — NOT installed per-project; the `/wiki-*` skills invoke scripts via `${CLAUDE_PLUGIN_ROOT}/scripts/`
- All navigation files (master index, sub-indices, log, overview) must exist
- The seed categories in `CATEGORIES.md` should match the user's domain — don't force AI defaults
