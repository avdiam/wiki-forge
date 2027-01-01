# Changelog

Notable changes to wiki-forge, newest first. Versions follow
[Semantic Versioning](https://semver.org); before 1.0, minor versions may
include breaking changes. Patch releases are grouped under their minor version.

## Unreleased

Working toward 1.0.0.

## 0.31 (January 2027)

- `/wiki-ingest <path> --auto` and `/wiki-ingest all new --auto` ingest without
  waiting at the approval gates: each gate takes its recommended choice. Sources
  that hit a hard stop (more than 5 contradictions, a likely credential) are set
  aside unwritten and reported. A batch stops after 10 ingests.
- `/wiki-capture <source> --auto` captures and then ingests the same way.
- Auto ingests are marked `Approval: auto` in the commit and `log.md`, and every
  new `ingest_log.jsonl` row has an `approval` field.

## 0.30 (December 2026)

- After saving an answer that holds at least two facts missing from the concept,
  entity and comparison pages, `/wiki-query` offers to crystallize it. The check
  uses no model call. `--crystallize` skips the offer.
- `/wiki-crystallize` can propose a new page for a fact with no home, if a source
  has more than three sentences on the subject. Each new page is approved
  separately.
- Every crystallize decision, including a declined offer, is recorded in
  `.meta/crystallize_log.jsonl`.
- An ingest can rename a page in a single commit. Closing an ingest no longer
  fails when the report has text after the commit hash.

## 0.29 (December 2026)

- An ingest that would add a broken link, orphan, duplicate or malformed claim
  ID, one-way contradiction, unresolved typed link or missing source file is no
  longer committed. The ingestor gets one fix pass; if the problem remains, its
  pages are restored and copies are kept in a temp folder.

## 0.28 (December 2026)

- Promotional-text patterns for the source pre-screen come from the wiki's
  domain profile instead of being hard-coded.
- The marketplace is now named `wiki-forge`: install with
  `claude plugin install wiki-forge@wiki-forge`.
- README, `llms.txt` and the plugin listing rewritten for public use.
- Lint reports a page as `stale` only when its linked content changed, and
  `stale_source` only for sources that can be polled.
- `check_source_freshness.py --rebaseline` accepts a reviewed upstream change
  as the new baseline.
- 0.28.7: fixes for Python 3.9 (profile writing in `/wiki-init`, source-drift
  marking, batch capture), a leak-guard test, and a CI workflow for Linux,
  Windows and macOS.
- 0.28.8: agent run times read from a transcript no longer count records written
  before the dispatch, and `page_outline.py` prints non-Latin headings on
  Windows consoles.
- 0.28.9: the last seven scripts that printed in the console's own encoding now
  print UTF-8, with a test that covers every script.
- 0.28.10: the mechanical lint reads the vault once instead of once per anchored
  claim (about two minutes down to two seconds on a 700-page wiki), and surveys
  read small pages whole.

## 0.26–0.27 (December 2026)

- `/wiki-init` asks for the wiki's domain, base profile, trusted hosts, people
  category and writing preferences. `--reconfigure` changes them later.
- Schema templates per profile, and domain-neutral example text.

## 0.23–0.25 (December 2026)

- Queries and surveys read large pages by section instead of in full.
- `/wiki-summarize` caps how many pages it reads for hub topics.
- `/wiki-crystallize` plans merges more accurately and detects duplicates.

## 0.20–0.22 (December 2026)

- Per-wiki domain profiles (`domain_config.py`).
- A retrieval evaluation harness; search indexes page bodies and weights titles.

## 0.18–0.19 (November–December 2026)

- Ingest reads only the relevant sections of large pages it edits.
- `/wiki-query` templates (`gaps`, `debate`, `insight`) and table output.

## 0.10–0.17 (November 2026)

- **Breaking (0.10.0):** removed the clipper integration and the
  `--dual-claude` option.
- Smaller writing schema, and subagents that start with less context.
- Helper scripts for ingest, commits, telemetry and closing operations.

## 0.5–0.9 (May–June 2026)

- Source tags at capture, the scale audit, `/wiki-corroborate` and `/wiki-ask`.
