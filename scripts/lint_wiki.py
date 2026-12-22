#!/usr/bin/env python3
"""Mechanical lint checks for the wiki.

Fast deterministic checks only. Semantic checks (unacknowledged
contradictions, category drift, stale facts) are left to the wiki-linter
subagent, which reads flagged pages with LLM reasoning.

Checks:
    - orphans                 pages with no inbound [[wikilinks]]
    - broken_links            wikilinks pointing at pages that don't exist
    - missing_frontmatter     pages missing required fields
    - stale                   stale:true OR a source ingested later links here without an edit (90-day grace)
    - low_confidence          confidence < 0.5
    - index_drift             page dirs vs pages/indexes/index-*.md mismatch
    - source_backlog          vault/ files with no matching pages/sources/ page
    - broken_sources          sources: frontmatter entries pointing to missing vault files
    - overview_staleness      overview.md refresh marker lags log.md ingest count by >=5
    - single_page_categories  categories with exactly one page (folds should be flat)
    - long_summary            summary: fields >30 words or multi-sentence
    - stale_source            pollable source pages captured > 180 days ago and not polled since (or bad captured:)
    - drifted_sources         source pages flagged source_drifted:true by check_source_freshness.py
    - duplicate_sources       two or more source pages sharing the same source_hash
    - asymmetric_contradictions  A contradicts B but B doesn't list A
    - invalid_typed_links     wikilinks in contradicts:/supersedes:/superseded_by: that don't resolve
    - artifact_presence       opted-in pages lacking any structural artifact (code/table/procedure/quote/deflist)
    - unresolved_link_hubs    slugs with >=10 incoming wikilinks but no page (stub candidates)
    - drifted_stubs           pages with stub-prose markers but no verify:true (shape drift)
    - cascade_review          at-risk anchored claims + their evidence-chain blast radius (A3)
    - schema_doc_consistency  AGENTS.md version banner vs newest SCHEMA_CHANGELOG.md entry + CLAUDE.md @-include pointer integrity

Sidecar config (optional) — `<wiki>/.meta/lint-config.json`:
    Gates the `artifact_presence` check. The check flags pages that lack
    any structural artifact — fenced code blocks, GFM tables, numbered
    procedures (>=2 entries), attributed block quotes (`> "..."`), or
    definition lists (`**term** -- defn`, >=2 entries). Patterns are
    domain-agnostic; what differs across wikis is which page categories
    *should* expect them.

    Schema:  {"artifact_check_categories": ["cat-a", "cat-b", ...]}

    Empty or missing allowlist -> check is silent (the default for fresh
    wikis). Source-summary pages are always excluded (raw-citation transit
    layer, not synthesized content). Soft-warning severity; never blocking.
    Cross-domain rationale: philosophy / history wikis legitimately have
    pure-prose pages where requiring code/tables would be wrong. The
    opt-in mechanism keeps the check useful for technical wikis without
    forcing IT-flavor conventions on every domain.

Usage:
    python lint_wiki.py <wiki-root> [--json]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path

import cascade_claim
from constants import PAGE_TYPES
from frontmatter import parse_frontmatter
from source_backlog import compute_backlog

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")


# ---------------------------------------------------------------------------
# File layout (the checks are grouped by kind; build_report() near the bottom
# owns the canonical run order + JSON key order):
#   MODULE CONSTANTS        — schema-fundamental thresholds / regexes / fields
#   SHARED CORE             — collect_pages, find_wikilinks, parsing/config helpers
#   PER-PAGE (RULE) CHECKS  — frontmatter / prose / schema checks (14)
#   GRAPH CHECKS            — wikilink-graph / cross-page checks (7)
#   FILESYSTEM / LOG CHECKS — vault backlog, broken sources, overview staleness (3)
#   ORCHESTRATION & CLI     — build_report (fixed order), render_human, main
# Each check-specific constant sits immediately above the function that owns it.
# ---------------------------------------------------------------------------


# === MODULE CONSTANTS ===
REQUIRED_FIELDS = ["title", "type", "category", "summary", "confidence", "sources", "last_updated"]
STALE_DAYS = 90
WIKILINK_RE = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]+)?(?:\|[^\]]+)?\]\]")
AMBIGUOUS_MARKER_RE = re.compile(r"\*\[AMBIGUOUS\]\*")
CLAIM_TAG_SCOPE_TYPES = {"concepts", "entities", "comparisons", "syntheses"}
# Claim-ID anchors (A2). Well-formed: `{#claim-<slug>}` with slug [a-z0-9-]+.
# Loose pattern catches malformed slugs (uppercase / underscore / space) that
# the strict pattern would silently skip — surfaced as a lint issue.
CLAIM_ID_RE = re.compile(r"\{#(claim-[a-z0-9-]+)\}")
CLAIM_ID_LOOSE_RE = re.compile(r"\{#\s*claim[-_A-Za-z0-9 ]*\}")
CLAIM_ID_FULL_RE = re.compile(r"^\{#claim-[a-z0-9-]+\}$")


# === SHARED CORE: page loading, wikilink/typed-edge parsing, config ===
def collect_pages(wiki_root: Path) -> dict:
    """Collect all pages from type directories directly under wiki root."""
    pages: dict = {}
    for page_type in PAGE_TYPES:
        type_dir = wiki_root / "pages" / page_type
        if not type_dir.is_dir():
            continue
        for md in sorted(type_dir.glob("*.md")):
            try:
                text = md.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            pages[md.stem] = {
                "path": md.relative_to(wiki_root).as_posix(),
                "type": page_type,
                "frontmatter": parse_frontmatter(text),
                "body": text,
            }
    return pages


def find_wikilinks(text: str) -> list[str]:
    return [m.group(1).strip() for m in WIKILINK_RE.finditer(text)]


TYPED_EDGE_FIELDS = ("contradicts", "supersedes", "superseded_by")
TYPED_LINK_RE = re.compile(r"^\[\[([^\]|#]+?)(?:#[^\]|]+)?(?:\|[^\]]+)?\]\]$")


def _extract_typed_targets(field_value) -> list[str]:
    """Extract slugs from a typed-edge frontmatter value.

    Canonical shape is a YAML quoted-flow list: ["[[slug-a]]", "[[slug-b]]"].
    Tolerates a single string for forgiving authoring. Entries that don't
    parse as wikilinks are silently dropped here — `check_invalid_typed_links`
    surfaces those by comparing against the page set, so we don't double-flag.
    """
    if not field_value:
        return []
    if isinstance(field_value, str):
        candidates = [field_value]
    elif isinstance(field_value, list):
        candidates = [v for v in field_value if isinstance(v, str)]
    else:
        return []
    targets: list[str] = []
    for c in candidates:
        m = TYPED_LINK_RE.match(c.strip())
        if m:
            targets.append(m.group(1).strip())
    return targets


# Authoritative category list — loaded at runtime from wiki/CATEGORIES.md.
# Single source of truth as of the 2026-05-13 schema decomposition; the
# previous hardcoded frozenset was a manual-sync contract with drift risk
# (see dev/archive/2026-05-13-wiki-agents.md-refactor.md § Finding 1).
def load_authoritative_categories(wiki_root: Path) -> frozenset[str]:
    """Parse category slugs from wiki/CATEGORIES.md's enumerated list.

    Looks for the H2 header `## Authoritative category list` and extracts
    each bullet's slug — the text between the first backtick pair on lines
    matching `- `<slug>` — <description>`. The list terminates at the next
    `#`-prefixed header.
    """
    categories_path = wiki_root / "CATEGORIES.md"
    if not categories_path.is_file():
        print(
            f"error: {categories_path} missing — required since the "
            f"2026-05-13 schema decomposition. See dev/archive/2026-05-13-wiki-agents.md-refactor.md.",
            file=sys.stderr,
        )
        sys.exit(2)
    text = categories_path.read_text(encoding="utf-8")
    in_list = False
    cats: set[str] = set()
    for line in text.splitlines():
        if line.startswith("## Authoritative category list"):
            in_list = True
            continue
        if in_list and line.startswith("#"):
            break
        if in_list and line.lstrip().startswith("- `"):
            try:
                slug = line.split("`", 2)[1]
                if slug:
                    cats.add(slug)
            except IndexError:
                continue
    if not cats:
        print(f"error: no categories parsed from {categories_path}", file=sys.stderr)
        sys.exit(2)
    return frozenset(cats)


def load_lint_config(wiki_root: Path) -> dict:
    """Load `<wiki>/.meta/lint-config.json`. Returns {} when absent or unparseable.

    Schema: `{"artifact_check_categories": [...], "stale_days": 90,
    "stale_source_days": 180}`. The two thresholds are domain tuning (a
    fast-moving field wants short windows); absent keys use the module defaults.
    Empty / missing allowlist means the artifact-presence check is silent —
    new wikis stay quiet by default until categories are explicitly opted in.
    """
    config_path = wiki_root / ".meta" / "lint-config.json"
    if not config_path.is_file():
        return {}
    try:
        return json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


# Universal structural-artifact patterns. A page passes if any one fires.
# Single-instance patterns (one match is enough): fenced code, GFM table
# separator (the `|---|` row that must exist for a real table), attributed
# block-quote opener (`> "` or smart-quote variant).
ARTIFACT_PATTERNS_ANY: dict[str, re.Pattern] = {
    "fenced_code": re.compile(r"^```", re.MULTILINE),
    "table": re.compile(r"^\|[\s:|\-]+\|\s*$", re.MULTILINE),
    "attributed_quote": re.compile(r"^>\s*[\"“]", re.MULTILINE),
}
# Multi-instance patterns (≥2 matches): a single `1.` line isn't a procedure;
# a single `**term** — defn` line isn't a definition list.
ARTIFACT_PATTERNS_MULTI: dict[str, tuple[re.Pattern, int]] = {
    "numbered_step": (re.compile(r"^\d+\.\s+\S", re.MULTILINE), 2),
    "definition_list": (re.compile(r"^\*\*[^*\n]+\*\*\s*[—–\-]\s+\S", re.MULTILINE), 2),
}


def _strip_frontmatter(body: str) -> str:
    """Drop YAML frontmatter so its pipes don't false-positive the table check."""
    if body.startswith("---\n"):
        end = body.find("\n---\n", 4)
        if end != -1:
            return body[end + 5:]
    return body


def _has_artifact(body: str) -> bool:
    """True if body contains any structural artifact pattern."""
    text = _strip_frontmatter(body)
    for pat in ARTIFACT_PATTERNS_ANY.values():
        if pat.search(text):
            return True
    for pat, threshold in ARTIFACT_PATTERNS_MULTI.values():
        if len(pat.findall(text)) >= threshold:
            return True
    return False


def _find_vault_dir(wiki_root: Path) -> Path:
    """Find the vault/ directory (sibling to wiki/)."""
    return wiki_root.parent / "vault"


# === PER-PAGE (RULE) CHECKS: frontmatter / prose / schema ===
SOURCELESS_STUB_ORIGINS = {"hub", "planned"}


def check_missing_frontmatter(pages: dict) -> list[dict]:
    issues: list[dict] = []
    for slug, info in pages.items():
        fm = info["frontmatter"]
        missing = [f for f in REQUIRED_FIELDS if not fm.get(f) and fm.get(f) != 0]
        # Carve-out: hub and planned stubs are defined by `sources: []`. The
        # `stub_origin:` field + `verify: true` carry the metadata that would
        # normally come from a source — don't double-flag those.
        if "sources" in missing and fm.get("stub_origin") in SOURCELESS_STUB_ORIGINS:
            missing = [f for f in missing if f != "sources"]
        if missing:
            issues.append({"page": info["path"], "missing": missing})
    return issues


def _iso_date(value) -> date | None:
    try:
        return datetime.strptime(str(value), "%Y-%m-%d").date()
    except ValueError:
        return None


LOG_INGEST_RE = re.compile(r"^## \[(\d{4}-\d{2}-\d{2})[^\]]*\] ingest\b")


def ingest_dates(wiki_root: Path) -> dict[str, date]:
    """Slug → date of the ingest that created it, from `log.md` `- Created:` lines.

    Accepts every form append_log.py has written (`pages/sources/x.md`,
    `sources/x`, bare `x`). First creation wins.
    """
    log_path = wiki_root / "log.md"
    out: dict[str, date] = {}
    if not log_path.is_file():
        return out
    current: date | None = None
    for line in log_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        if line.startswith("## "):
            m = LOG_INGEST_RE.match(line)
            current = _iso_date(m.group(1)) if m else None
        elif current and line.startswith("- Created:"):
            for token in line[len("- Created:"):].split(","):
                slug = token.strip().replace("\\", "/").split("/")[-1]
                slug = slug[:-3] if slug.endswith(".md") else slug
                if slug:
                    out.setdefault(slug, current)
    return out


def check_stale(pages: dict, days: int = STALE_DAYS,
                ingested: dict[str, date] | None = None) -> list[dict]:
    """Pages marked `stale: true`, plus pages with unmerged newer sources.

    Age alone is not staleness: a page untouched for months is usually just
    finished (s160: 572 age-only flags, 0 stale facts in the linter's sample).
    The signal is a non-source page that a source page ingested *after* the
    page's `last_updated` links to, while the page itself was not edited:
    newer material on its topic arrived and was not merged.
    A source's ingest date comes from `ingested` (`ingest_dates()`, the
    log.md creation date), else its `captured:`. Not its `last_updated`:
    later touch-ups bump that and would fake newness.
    `days` is a grace window: a page edited within it is never flagged, so
    hubs that new sources link to in passing don't churn. Source pages are
    snapshots and only flag on `stale: true` (`stale_source` covers them).
    """
    ingested = ingested or {}
    issues: list[dict] = []
    cutoff = date.today() - timedelta(days=days)
    newer: dict[str, list[str]] = {}
    for s_slug, src in pages.items():
        if src["type"] != "sources":
            continue
        s_date = ingested.get(s_slug) or _iso_date(src["frontmatter"].get("captured"))
        if s_date is None:
            continue
        for target in set(find_wikilinks(src["body"])):
            page = pages.get(target)
            if page is None or page["type"] == "sources":
                continue
            last = _iso_date(page["frontmatter"].get("last_updated"))
            if last is not None and last < cutoff and s_date > last:
                newer.setdefault(target, []).append(s_slug)
    for slug, info in pages.items():
        fm = info["frontmatter"]
        if fm.get("stale") is True:
            issues.append({"page": info["path"], "reason": "stale: true in frontmatter"})
        elif slug in newer:
            srcs = sorted(newer[slug])
            issues.append({"page": info["path"], "newer_sources": srcs,
                           "reason": f"last_updated {fm.get('last_updated')}; "
                                     f"{len(srcs)} newer source(s) link here without an edit: "
                                     + ", ".join(srcs)})
    return issues


def check_low_confidence(pages: dict) -> list[dict]:
    issues: list[dict] = []
    for slug, info in pages.items():
        conf = info["frontmatter"].get("confidence")
        if isinstance(conf, (int, float)):
            if conf < 0.0 or conf > 1.0:
                issues.append({"page": info["path"], "confidence": conf, "reason": "out of range (must be 0.0-1.0)"})
            elif conf < 0.5:
                issues.append({"page": info["path"], "confidence": conf})
    return issues


def check_missing_source_type(pages: dict) -> list[str]:
    """Source pages lacking a source_type field (required for pages/sources/ only)."""
    issues: list[str] = []
    for slug, info in pages.items():
        if info["type"] != "sources":
            continue
        if not info["frontmatter"].get("source_type"):
            issues.append(info["path"])
    return sorted(issues)


def check_needs_verification(pages: dict) -> list[str]:
    """Pages flagged `verify: true` — review queue for claims needing corroboration."""
    return sorted(
        info["path"] for info in pages.values()
        if info["frontmatter"].get("verify") is True
    )


def check_excessive_ambiguous(pages: dict, threshold: int = 3) -> list[str]:
    """Pages with more than `threshold` *[AMBIGUOUS]* markers in body.

    Concept / entity / comparison / synthesis pages only — source pages
    are exempt by convention (source fidelity carried by source_type).
    Per wiki/AGENTS.md "Claim-tag markers" rule.
    """
    flagged = []
    for info in pages.values():
        if info["type"] not in CLAIM_TAG_SCOPE_TYPES:
            continue
        if len(AMBIGUOUS_MARKER_RE.findall(info["body"])) > threshold:
            flagged.append(info["path"])
    return sorted(flagged)


def check_claim_ids(pages: dict) -> list[dict]:
    """Claim-ID anchor hygiene (A2). Concept/entity/comparison/synthesis pages.

    Two issue kinds, each as `{page, claim_id, reason}`:
      - **duplicate** — the same `{#claim-<slug>}` appears more than once on a
        page. Anchors must be unique per page so `[[page#claim-id]]` resolves
        to a single claim (`/wiki-trace` takes the first hit).
      - **malformed** — a `{#claim...}` anchor whose slug is not `[a-z0-9-]+`
        (uppercase, underscore, or a space after `#`). Silently unresolvable
        otherwise — the strict matcher skips it.

    Per wiki/AGENTS.md "Claim-ID anchors" rule.
    Opt-in convention: absence of any anchor is never an issue.
    """
    issues: list[dict] = []
    for info in pages.values():
        if info["type"] not in CLAIM_TAG_SCOPE_TYPES:
            continue
        body = info["body"]
        for cid, count in Counter(CLAIM_ID_RE.findall(body)).items():
            if count > 1:
                issues.append(
                    {"page": info["path"], "claim_id": cid, "reason": f"duplicate (x{count})"}
                )
        for anchor in CLAIM_ID_LOOSE_RE.findall(body):
            if not CLAIM_ID_FULL_RE.match(anchor):
                issues.append(
                    {"page": info["path"], "claim_id": anchor, "reason": "malformed slug"}
                )
    return sorted(issues, key=lambda d: (d["page"], d["claim_id"]))


def check_drifted_sources(pages: dict) -> list[str]:
    """Source pages flagged `source_drifted: true` by check_source_freshness.py.

    The polling script edits the source page to add this flag (and an
    inline `> [!WARNING] Source drift detected` callout) when the
    upstream URL's extracted main content no longer matches the slug's
    first-ever baseline_hash. Surfacing the flag at lint time gives the
    user a review queue: re-capture (see `compose_drift_queue.py`), or
    investigate whether the drift is material.

    Phase-2 mitigation for failure mode #8 (dynamic-data
    mismatch). `check_stale_source` flags age; this flags actual drift.
    """
    return sorted(
        info["path"] for info in pages.values()
        if info["type"] == "sources"
        and info["frontmatter"].get("source_drifted") is True
    )


def check_duplicate_sources(pages: dict) -> list[dict]:
    """Source pages sharing a `source_hash:`.

    Content-hash dedup phase 3 (phases 1-2 wired the hash into ingest +
    pre-write probe session 12, 2026-04-20). Groups `pages/sources/*.md` pages by
    `source_hash:` frontmatter and surfaces any group with more than one
    page — pre-mechanism duplicates that slipped through before the
    `/wiki-ingest` step-3 probe was wired up. Robust to filename / URL /
    date-slug variations that slug-based and URL-based dedup miss.

    Pages without `source_hash:` are skipped (legacy or non-source pages).
    Emitted shape: `{"hash": "<16hex>", "pages": ["pages/sources/a.md", ...]}`,
    sorted by group size descending then by hash for stable output.
    """
    groups: dict[str, list[str]] = {}
    for info in pages.values():
        if info["type"] != "sources":
            continue
        h = info["frontmatter"].get("source_hash")
        if not h:
            continue
        groups.setdefault(str(h), []).append(info["path"])
    issues: list[dict] = []
    for h, paths in groups.items():
        if len(paths) > 1:
            issues.append({"hash": h, "pages": sorted(paths)})
    issues.sort(key=lambda r: (-len(r["pages"]), r["hash"]))
    return issues


STALE_SOURCE_DAYS = 180


def _last_checked(wiki_root: Path) -> dict[str, date]:
    """Latest real poll date per slug from `.meta/source_freshness.jsonl`.

    A real poll fetched the URL: rows with `http_status` "skipped" (no URL,
    paywalled) or "error" (network failure) don't count as a check.
    """
    path = wiki_root / ".meta" / "source_freshness.jsonl"
    out: dict[str, date] = {}
    if not path.is_file():
        return out
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if row.get("http_status") in ("skipped", "error", None):
            continue
        polled = _iso_date(str(row.get("polled_at", ""))[:10])
        slug = row.get("slug")
        if polled and isinstance(slug, str) and (slug not in out or polled > out[slug]):
            out[slug] = polled
    return out


def check_stale_source(pages: dict, wiki_root: Path, days: int = STALE_SOURCE_DAYS) -> list[dict]:
    """Source pages due a freshness poll, plus malformed `captured:` fields.

    The queue `check_source_freshness.py --stale-only` drains: a source
    captured more than `days` ago, with an upstream URL the poller can fetch
    (not paywalled), and no real poll within `days`. Paywalled and URL-less
    sources are never pollable, so age alone would flag them forever (s160:
    272 of 315 age-only flags). Addresses failure mode #8
    (dynamic-data mismatch); `drifted_sources` reports what the polls find.
    """
    from check_source_freshness import is_paywalled, read_url_from_vault, resolve_vault_path
    issues: list[dict] = []
    today = date.today()
    cutoff = today - timedelta(days=days)
    checked = _last_checked(wiki_root)
    for slug, info in pages.items():
        if info["type"] != "sources":
            continue
        fm = info["frontmatter"]
        captured = fm.get("captured")
        if not isinstance(captured, str):
            issues.append({"page": info["path"], "reason": "captured: missing"})
            continue
        dt = _iso_date(captured)
        if dt is None:
            issues.append({"page": info["path"], "reason": f"captured: '{captured}' unparseable"})
            continue
        if dt >= cutoff or (slug in checked and checked[slug] >= cutoff):
            continue
        sources = fm.get("sources") if isinstance(fm.get("sources"), list) else []
        vault_file = resolve_vault_path(wiki_root, sources)
        url = read_url_from_vault(vault_file) if vault_file else None
        if url is None or is_paywalled(url):
            continue
        last = f"last polled {checked[slug].isoformat()}" if slug in checked else "never polled"
        issues.append({"page": info["path"],
                       "reason": f"captured {captured} ({(today - dt).days} days old), {last}; "
                                 f"run check_source_freshness.py --stale-only"})
    return issues


def check_single_page_categories(pages: dict) -> list[dict]:
    """Flag categories with exactly one page — per wiki/CATEGORIES.md 'never create a category with a single page'."""
    from collections import defaultdict
    buckets: dict[tuple[str, str], list[str]] = defaultdict(list)
    for info in pages.values():
        category = info["frontmatter"].get("category") or "uncategorized"
        buckets[(info["type"], category)].append(info["path"])
    issues: list[dict] = []
    for (page_type, category), paths in sorted(buckets.items()):
        if len(paths) == 1 and category != "uncategorized":
            issues.append({
                "page_type": page_type,
                "category": category,
                "page": paths[0],
            })
    return issues


def check_single_source_unverified(pages: dict) -> list[dict]:
    """Flag concept/entity/comparison/synthesis pages with one source, confidence > 0.6, and no verify flag.

    Per wiki/AGENTS.md "Single-source standalone pages" rule: a new page with
    exactly one source must satisfy one of (confidence ≤ 0.6, verify: true,
    explicit user pre-approval at the takeaway gate). The first two are
    detectable in frontmatter; the third is undetectable from the page alone,
    so this check produces a soft-warning review queue rather than a hard
    error. Existing pages predating the rule are part of the queue and can
    be cleaned up incrementally.

    Source-summary pages are excluded — they're the raw-citation transit
    layer, not synthesized claims.
    """
    issues: list[dict] = []
    for info in pages.values():
        if info["type"] == "sources":
            continue
        sources = info["frontmatter"].get("sources")
        if not isinstance(sources, list):
            continue
        # Filter empty/whitespace entries
        src_count = len([s for s in sources if isinstance(s, str) and s.strip()])
        if src_count != 1:
            continue
        try:
            conf = float(info["frontmatter"].get("confidence", 0))
        except (TypeError, ValueError):
            continue
        if conf <= 0.6:
            continue
        verify = info["frontmatter"].get("verify", False)
        if str(verify).lower() == "true":
            continue
        issues.append({
            "page": info["path"],
            "confidence": conf,
            "page_type": info["type"],
        })
    return issues


def check_unknown_category(wiki_root: Path, pages: dict) -> list[dict]:
    """Flag pages whose `category:` is not in the authoritative list.

    Per wiki/CATEGORIES.md (single source of truth since the 2026-05-13
    schema decomposition), categories are an enumerated taxonomy. Pages
    with an unknown category are a hard error — the agent cannot silently
    introduce new categories. Adding to the list requires editing
    CATEGORIES.md + bumping the schema version banner in AGENTS.md +
    appending a SCHEMA_CHANGELOG.md entry.

    Pages missing a `category:` field are caught by `check_missing_frontmatter`
    and not double-flagged here.
    """
    authoritative = load_authoritative_categories(wiki_root)
    issues: list[dict] = []
    for info in pages.values():
        category = info["frontmatter"].get("category")
        if category is None or not str(category).strip():
            continue  # missing-frontmatter check owns this
        if category not in authoritative:
            issues.append({"page": info["path"], "category": category})
    return issues


SUMMARY_WORD_THRESHOLD = 30
MID_SENTENCE_RE = re.compile(r"[.!?]\s+[A-Z]")


def check_long_summary(pages: dict) -> list[dict]:
    """Flag summaries that exceed ~30 words or contain more than one sentence.

    Rationale: update_index.py pulls the summary field directly into sub-index
    entries. Multi-sentence or bloated summaries degrade retrieval hints and
    make the index file harder to scan.
    """
    issues: list[dict] = []
    for info in pages.values():
        summary = info["frontmatter"].get("summary")
        if not isinstance(summary, str):
            continue
        summary_clean = summary.strip()
        if not summary_clean:
            continue
        word_count = len(summary_clean.split())
        # Multi-sentence heuristic: a sentence-terminal (., !, ?) followed by
        # whitespace and a capital letter, anywhere except the very end.
        body = re.sub(r"[.!?]+$", "", summary_clean)
        multi_sentence = bool(MID_SENTENCE_RE.search(body))
        if word_count > SUMMARY_WORD_THRESHOLD or multi_sentence:
            reasons = []
            if word_count > SUMMARY_WORD_THRESHOLD:
                reasons.append(f"{word_count} words (>{SUMMARY_WORD_THRESHOLD})")
            if multi_sentence:
                reasons.append("multi-sentence")
            issues.append({
                "page": info["path"],
                "reason": ", ".join(reasons),
                "word_count": word_count,
            })
    return issues


def check_artifact_presence(pages: dict, config: dict) -> list[dict]:
    """Flag pages in opted-in categories that lack any structural artifact.

    Universal patterns recognized: fenced code blocks, GFM tables, numbered
    procedures (≥2 entries), block-quote attributions, definition lists
    (≥2 entries). A page passes if any one pattern is present.

    The check fires only for pages whose `category:` is in the
    `artifact_check_categories` allowlist of `.meta/lint-config.json`. Default
    empty allowlist → check is silent on fresh wikis (per the cross-domain
    framing: a philosophy or history wiki may legitimately have pure-prose
    pages; the user opts in specific categories rather than the script
    deciding).

    Source-summary pages are excluded — they're the raw-citation transit
    layer, not synthesized content where operational artifacts are expected.
    Soft-warning severity; never blocking.
    """
    allowlist = set(config.get("artifact_check_categories") or [])
    if not allowlist:
        return []
    issues: list[dict] = []
    for slug, info in pages.items():
        if info["type"] == "sources":
            continue
        category = info["frontmatter"].get("category")
        if category not in allowlist:
            continue
        if not _has_artifact(info["body"]):
            issues.append({"page": info["path"], "category": category})
    return issues


# === GRAPH CHECKS: wikilink-graph / cross-page relationships ===
def check_orphans(pages: dict) -> list[str]:
    referenced: set[str] = set()
    for slug, info in pages.items():
        for link in find_wikilinks(info["body"]):
            if link != slug:  # a self-link is not an inbound link
                referenced.add(link)
    return sorted(slug for slug in pages if slug not in referenced)


def check_broken_links(pages: dict) -> list[dict]:
    broken: list[dict] = []
    slugs = set(pages.keys())
    for slug, info in pages.items():
        for link in find_wikilinks(info["body"]):
            if link not in slugs:
                broken.append({"page": info["path"], "target": link})
    return broken


def check_index_drift(wiki_root: Path, pages: dict) -> dict:
    """Check for drift between page dirs and pages/indexes/index-*.md files."""
    indexes_dir = wiki_root / "pages" / "indexes"
    index_text = ""
    found_indices = False
    if not indexes_dir.is_dir():
        return {"missing_index": True, "in_pages_not_index": [], "in_index_not_pages": []}
    for idx_file in sorted(indexes_dir.glob("index-*.md")):
        found_indices = True
        try:
            index_text += idx_file.read_text(encoding="utf-8") + "\n"
        except OSError:
            continue

    if not found_indices:
        return {"missing_index": True, "in_pages_not_index": [], "in_index_not_pages": []}

    index_slugs = set(find_wikilinks(index_text))
    page_slugs = set(pages.keys())
    return {
        "missing_index": False,
        "in_pages_not_index": sorted(page_slugs - index_slugs),
        "in_index_not_pages": sorted(index_slugs - page_slugs),
    }


def check_asymmetric_contradictions(pages: dict) -> list[dict]:
    """For each page A listing `contradicts: [B, ...]`, verify B lists A back.

    The `contradicts:` relationship is symmetric: A contradicting B implies B
    contradicts A. One-way edges are typically a backfill miss or a typo.
    """
    issues: list[dict] = []
    for slug, info in pages.items():
        targets = _extract_typed_targets(info["frontmatter"].get("contradicts"))
        for target in targets:
            target_info = pages.get(target)
            if target_info is None:
                # broken target is reported by check_invalid_typed_links
                continue
            inverse = _extract_typed_targets(target_info["frontmatter"].get("contradicts"))
            if slug not in inverse:
                issues.append({
                    "page": info["path"],
                    "missing_inverse": target,
                })
    return issues


def check_invalid_typed_links(pages: dict) -> list[dict]:
    """Wikilinks in contradicts:/supersedes:/superseded_by: must resolve.

    Mirrors `check_broken_links` for the frontmatter typed-edge fields. The
    body-wikilink check doesn't read frontmatter, so without this a typo'd
    `contradicts: ["[[gone-slug]]"]` would slip through.
    """
    issues: list[dict] = []
    slugs = set(pages.keys())
    for slug, info in pages.items():
        for field in TYPED_EDGE_FIELDS:
            for target in _extract_typed_targets(info["frontmatter"].get(field)):
                if target not in slugs:
                    issues.append({
                        "page": info["path"],
                        "field": field,
                        "target": target,
                    })
    return issues


UNRESOLVED_HUB_THRESHOLD = 10


def check_unresolved_link_hubs(pages: dict, threshold: int = UNRESOLVED_HUB_THRESHOLD) -> list[dict]:
    """Slugs with >=threshold incoming [[wikilinks]] that don't resolve to a page.

    Soft-warning queue surfacing stub candidates for `/wiki-stub <slug>` (hub
    pattern). Counts self-references and aliased links the same as the body
    wikilink regex used elsewhere. Resolution check matches `check_broken_links`:
    target resolves iff `<slug>.md` exists in any of the five page-type dirs.

    Reuses the same regex shape as `list_unresolved_hubs.py` — duplicated
    intentionally for v1 per dev/archive/2026-05-13-wiki-stub-design.md. Refactor when a third
    caller appears.
    """
    inbound: dict[str, int] = {}
    page_slugs = set(pages.keys())
    for slug, info in pages.items():
        for target in find_wikilinks(info["body"]):
            target = target.strip()
            if not target or target == slug:
                continue
            inbound[target] = inbound.get(target, 0) + 1
    issues: list[dict] = []
    for target, count in inbound.items():
        if target in page_slugs:
            continue
        if count < threshold:
            continue
        issues.append({"slug": target, "inbound": count})
    issues.sort(key=lambda r: (-r["inbound"], r["slug"]))
    return issues


STUB_PROSE_MARKERS = [
    ("hub-section", "## Why this stub exists rather than silent absorption"),
    ("hub-callout", "⚠ needs verification — stub:"),  # ⚠ needs verification — stub:
    ("single-source-callout", "⚠ needs verification: single-source entity stub"),
    ("planned-callout", "⚠ planned research target"),
]


def check_drifted_stubs(pages: dict) -> list[dict]:
    """Pages whose body matches a stub-prose marker but lack `verify: true`.

    Forward shape-drift detector for the four verbatim stub markers (three
    callouts + the hub `## Why this stub exists` section heading). When any
    marker fires and `verify: true` is absent from frontmatter, the page has
    drifted off the codified stub contract — surface for backfill.

    Codified by dev/archive/2026-05-13-wiki-stub-design.md. Predicate is verbatim
    string match against the four contracts in skills/wiki-stub/SKILL.md (stub callout
    templates; AGENTS.md keeps the single-source one). The codex shape-drift bug the lint exists to catch is closed
    inline (pages/entities/codex.md gains the verbatim callout + verify:true), so
    expected hit count post-fix is 0; check is a forward sentinel for future
    drift.
    """
    issues: list[dict] = []
    for slug, info in pages.items():
        fm = info["frontmatter"]
        verify = fm.get("verify", False)
        if str(verify).lower() == "true":
            continue
        body = info["body"]
        for marker_id, marker in STUB_PROSE_MARKERS:
            if marker in body:
                issues.append({"page": info["path"], "marker": marker_id})
                break  # one hit per page is enough
    return issues


# === FILESYSTEM / LOG CHECKS: vault backlog, broken sources, overview staleness ===
def check_source_backlog(vault_dir: Path, pages: dict) -> list[str]:
    """Check for raw files anywhere under vault/ that have no corresponding source summary
    AND no skip stub.

    Recurses into subdirectories (e.g., vault/Web Articles/, vault/Clippings/),
    and excludes any path whose top-level segment begins with . or _ (matches the
    ingest-exclusion rule in the wiki-ingestor playbook). A file is "handled" if it
    either has a source page in wiki/pages/sources/ OR a stub in vault/.skipped/ —
    both are decisions recorded by the ingest flow; neither should re-surface as
    pending.

    Matching is content-identity-first: a vault file is handled if its
    `sha256[:16]` matches any source page's `source_hash:` frontmatter, OR
    (fallback) its filename stem matches a source/skip slug. Hash-first is what
    makes the check robust to the established practice of leaving the vault file
    with its non-canonical clipper-dropped name (spaces, caps, curly apostrophes,
    parens) while the source page gets a canonical kebab slug — under stem-only
    matching every such ingest became a permanent phantom backlog entry.
    """
    if not vault_dir.is_dir():
        return []
    # Slug + hash sets come from the already-loaded `pages` dict — no extra I/O.
    # The matching itself lives in source_backlog.compute_backlog, shared with
    # drill_state and the statusline so the three can't drift.
    source_slugs = {
        slug for slug, info in pages.items() if info["type"] == "sources"
    }
    source_hashes = {
        str(info["frontmatter"]["source_hash"])
        for info in pages.values()
        if info["type"] == "sources" and info["frontmatter"].get("source_hash")
    }
    skipped_dir = vault_dir / ".skipped"
    skipped_slugs: set[str] = set()
    if skipped_dir.is_dir():
        skipped_slugs = {p.stem for p in skipped_dir.glob("*.md")}
    return compute_backlog(vault_dir, source_slugs | skipped_slugs, source_hashes)


def check_broken_sources(vault_dir: Path, pages: dict) -> list[dict]:
    """Check that sources: frontmatter entries point to existing vault/ files.

    Frontmatter convention is full path from project root, e.g.
    'vault/Web Articles/2026-03-18-foo.md'. Resolve against vault_dir.parent.
    Fallback: if no 'vault/' prefix, treat as bare filename and search
    recursively in vault/.
    """
    issues: list[dict] = []
    for slug, info in pages.items():
        fm = info["frontmatter"]
        sources = fm.get("sources") or []
        if not isinstance(sources, list):
            continue
        for src in sources:
            if not isinstance(src, str):
                continue
            if src.startswith("vault/") or src.startswith("vault\\"):
                src_path = vault_dir.parent / Path(src.replace("\\", "/"))
            else:
                candidates = list(vault_dir.rglob(Path(src).name))
                src_path = candidates[0] if candidates else vault_dir / Path(src).name
            if not src_path.is_file():
                issues.append({"page": info["path"], "missing_source": src})
    return issues


OVERVIEW_MARKER_RE = re.compile(r"Mechanical refresh at ingest #(\d+)", re.IGNORECASE)
OVERVIEW_STALE_THRESHOLD = 5


def check_overview_staleness(wiki_root: Path) -> dict | None:
    """Compare overview.md's refresh marker against the ingest count in log.md.

    Returns a dict when the overview is >=5 ingests behind, or the marker is
    missing entirely. Returns None when fresh.
    """
    overview_path = wiki_root / "overview.md"
    log_path = wiki_root / "log.md"
    if not overview_path.is_file() or not log_path.is_file():
        return None

    try:
        overview_text = overview_path.read_text(encoding="utf-8", errors="ignore")
        log_text = log_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None

    match = OVERVIEW_MARKER_RE.search(overview_text)
    ingest_count = sum(1 for line in log_text.splitlines() if re.match(r"^## \[.*?\] ingest \|", line))

    if not match:
        if ingest_count == 0:
            return None
        return {
            "marker_ingest": None,
            "actual_ingests": ingest_count,
            "lag": ingest_count,
            "reason": "no refresh marker found in overview.md",
        }

    marker_n = int(match.group(1))
    lag = ingest_count - marker_n
    if lag >= OVERVIEW_STALE_THRESHOLD:
        return {
            "marker_ingest": marker_n,
            "actual_ingests": ingest_count,
            "lag": lag,
            "reason": f"overview.md last refreshed at ingest #{marker_n}; log.md shows {ingest_count} ingests ({lag} behind)",
        }
    return None


def check_cascade(pages: dict, vault_dir: Path) -> list[dict]:
    """Evidence-chain cascade review queue (A3).

    For each anchored `{#claim-<slug>}` on an *at-risk* page (verify: true,
    claim tagged AMBIGUOUS/INFERRED, or page contradicted), report the blast
    radius — the other pages/claims resting on the *same source* the at-risk
    claim rests on. Delegates the attribution + reverse-index to
    `cascade_claim.cascade`; see that module for the precedence rules and the
    S5 false-positive guard (a page citing a different source is never pulled
    in just because it wikilinks the at-risk page).

    Sparse by construction — gated on opt-in anchors AND an at-risk signal, so
    this is a focused review queue (like `needs_verification`), not a report.
    Each row: `{page, claim_id, at_risk, provenance, sources, dependents}`,
    where `dependents` is the per-source list of `{page, anchored_claims,
    unanchored_ambiguous}`.
    """
    vault_root = vault_dir if vault_dir and vault_dir.is_dir() else None
    issues: list[dict] = []
    for row in cascade_claim.cascade(pages, vault_root):
        issues.append(
            {
                "page": row["page"],
                "claim_id": row["claim_id"],
                "at_risk": row["at_risk"],
                "provenance": row["provenance"],
                "sources": row["sources"],
                "dependents": [
                    dep for b in row["blast_radius"] for dep in b["dependents"]
                ],
            }
        )
    return issues


# Schema-doc consistency — the descendant of the never-built `schema_sync` check.
# Version lives as a prose banner in AGENTS.md; CLAUDE.md is an @-include pointer;
# SCHEMA_CHANGELOG.md records one entry per bump (newest first).
SCHEMA_BANNER_RE = re.compile(r"\*\*Schema version:\*\*\s*(\d+)")
CHANGELOG_VERSION_RE = re.compile(r"^- \*\*v(\d+)\b", re.MULTILINE)
CLAUDE_POINTER_RE = re.compile(r"^@AGENTS\.md\s*$", re.MULTILINE)


def check_schema_doc_consistency(wiki_root: Path) -> list[dict]:
    """Flag drift among the schema-version source-of-truth docs.

    The wiki's schema version is a single prose banner — `> **Schema version:**
    N` — at the top of `AGENTS.md`. `CLAUDE.md` is a one-line `@AGENTS.md`
    @-include pointer (so Claude Code auto-loads the schema), and
    `SCHEMA_CHANGELOG.md` records one entry per bump, newest first. This check
    is the descendant of the never-built `schema_sync` check: the original
    byte-identical CLAUDE/AGENTS guard was made obsolete by the dual-file
    @-include shape, but the integrity need remained — and the gap let
    `CATEGORIES.md`'s stamp and this changelog's own preamble silently drift two
    bumps out of date (found by hand, 2026-06-16). Two invariants:

    A. The `AGENTS.md` banner version == the newest `SCHEMA_CHANGELOG.md` entry
       version. Catches "bumped the banner, forgot the changelog" (and inverse).
    B. `CLAUDE.md` is the `@AGENTS.md` pointer. Catches a broken or duplicated
       schema anchor.

    Each issue is ``{"kind": <str>, "detail": <str>}``. A missing file is itself
    an issue — the trio is load-bearing. Soft-warning severity; never blocking.
    """
    issues: list[dict] = []
    agents = wiki_root / "AGENTS.md"
    claude = wiki_root / "CLAUDE.md"
    changelog = wiki_root / "SCHEMA_CHANGELOG.md"

    # A — banner (AGENTS.md) vs newest changelog entry
    banner_ver: int | None = None
    if not agents.is_file():
        issues.append({"kind": "missing_file", "detail": "AGENTS.md not found"})
    else:
        m = SCHEMA_BANNER_RE.search(agents.read_text(encoding="utf-8"))
        if not m:
            issues.append({"kind": "missing_banner", "detail": "no '**Schema version:** N' banner in AGENTS.md"})
        else:
            banner_ver = int(m.group(1))

    changelog_ver: int | None = None
    if not changelog.is_file():
        issues.append({"kind": "missing_file", "detail": "SCHEMA_CHANGELOG.md not found"})
    else:
        m = CHANGELOG_VERSION_RE.search(changelog.read_text(encoding="utf-8"))
        if not m:
            issues.append({"kind": "missing_changelog_entry", "detail": "no '- **vN' entry in SCHEMA_CHANGELOG.md"})
        else:
            changelog_ver = int(m.group(1))

    if banner_ver is not None and changelog_ver is not None and banner_ver != changelog_ver:
        issues.append({
            "kind": "version_mismatch",
            "detail": f"AGENTS.md banner v{banner_ver} != newest SCHEMA_CHANGELOG.md entry v{changelog_ver}",
        })

    # B — CLAUDE.md @-include pointer integrity
    if not claude.is_file():
        issues.append({"kind": "missing_file", "detail": "CLAUDE.md not found"})
    elif not CLAUDE_POINTER_RE.search(claude.read_text(encoding="utf-8")):
        issues.append({"kind": "broken_pointer", "detail": "CLAUDE.md is not the '@AGENTS.md' @-include pointer"})

    return issues


# === ORCHESTRATION & CLI ===
def build_report(wiki_root: Path, vault_dir: Path | None = None, pages: dict | None = None) -> dict:
    if vault_dir is None:
        vault_dir = _find_vault_dir(wiki_root)
    if pages is None:
        pages = collect_pages(wiki_root)
    config = load_lint_config(wiki_root)
    return {
        "wiki_root": str(wiki_root),
        "vault_dir": str(vault_dir),
        "total_pages": len(pages),
        "checked_at": datetime.now().isoformat(timespec="seconds"),
        "orphans": check_orphans(pages),
        "broken_links": check_broken_links(pages),
        "missing_frontmatter": check_missing_frontmatter(pages),
        "stale": check_stale(pages, int(config.get("stale_days", STALE_DAYS)), ingest_dates(wiki_root)),
        "low_confidence": check_low_confidence(pages),
        "index_drift": check_index_drift(wiki_root, pages),
        "source_backlog": check_source_backlog(vault_dir, pages),
        "broken_sources": check_broken_sources(vault_dir, pages),
        "missing_source_type": check_missing_source_type(pages),
        "needs_verification": check_needs_verification(pages),
        "excessive_ambiguous": check_excessive_ambiguous(pages),
        "claim_id_issues": check_claim_ids(pages),
        "drifted_sources": check_drifted_sources(pages),
        "duplicate_sources": check_duplicate_sources(pages),
        "overview_staleness": check_overview_staleness(wiki_root),
        "single_page_categories": check_single_page_categories(pages),
        "unknown_category": check_unknown_category(wiki_root, pages),
        "single_source_unverified": check_single_source_unverified(pages),
        "long_summary": check_long_summary(pages),
        "stale_source": check_stale_source(pages, wiki_root,
                                           int(config.get("stale_source_days", STALE_SOURCE_DAYS))),
        "asymmetric_contradictions": check_asymmetric_contradictions(pages),
        "invalid_typed_links": check_invalid_typed_links(pages),
        "artifact_presence": check_artifact_presence(pages, config),
        "unresolved_link_hubs": check_unresolved_link_hubs(pages),
        "drifted_stubs": check_drifted_stubs(pages),
        "cascade_review": check_cascade(pages, vault_dir),
        "schema_doc_consistency": check_schema_doc_consistency(wiki_root),
    }


def structural_issues(pages: dict, vault_dir: Path) -> dict[str, set]:
    """Structural problems as hashable items, for `ingest_commit.py`'s pre-commit gate.

    Items, not counts: fixing one broken link while adding another leaves the
    count unchanged. Left out on purpose: `stale` / `stale_source` (they move by
    design and with the calendar) and `index_drift` (the index is regenerated
    from the pages, so page edits can't fix it).
    """
    return {
        "broken_links": {(i["page"], i["target"]) for i in check_broken_links(pages)},
        "orphans": {(pages[s]["path"],) for s in check_orphans(pages)},
        "claim_id_issues": {(i["page"], i["claim_id"], i["reason"]) for i in check_claim_ids(pages)},
        "asymmetric_contradictions": {(i["page"], i["missing_inverse"])
                                      for i in check_asymmetric_contradictions(pages)},
        "invalid_typed_links": {(i["page"], i["field"], i["target"]) for i in check_invalid_typed_links(pages)},
        "broken_sources": {(i["page"], i["missing_source"]) for i in check_broken_sources(vault_dir, pages)},
    }


def render_human(report: dict) -> str:
    lines = [
        f"Wiki lint — {report['wiki_root']}",
        f"Checked at: {report['checked_at']}",
        f"Total pages: {report['total_pages']}",
        "",
        f"Orphans:              {len(report['orphans'])}",
        f"Broken links:         {len(report['broken_links'])}",
        f"Missing frontmatter:  {len(report['missing_frontmatter'])}",
        f"Stale:                {len(report['stale'])}",
        f"Low confidence:       {len(report['low_confidence'])}",
        f"Source backlog:       {len(report['source_backlog'])}",
        f"Broken sources:      {len(report['broken_sources'])}",
        f"Missing source_type:  {len(report['missing_source_type'])}",
        f"Needs verification:   {len(report['needs_verification'])}",
        f"Excessive AMBIGUOUS:  {len(report['excessive_ambiguous'])}",
        f"Claim-ID issues:      {len(report.get('claim_id_issues', []))}",
        f"Drifted sources:      {len(report['drifted_sources'])}",
        f"Duplicate sources:    {len(report.get('duplicate_sources', []))}",
        f"Single-page cats:     {len(report['single_page_categories'])}",
        f"Unknown categories:   {len(report['unknown_category'])}",
        f"Single-source unverified: {len(report.get('single_source_unverified', []))}",
        f"Long summaries:       {len(report['long_summary'])}",
        f"Stale sources:        {len(report['stale_source'])}",
        f"Asymmetric contradicts: {len(report['asymmetric_contradictions'])}",
        f"Invalid typed links:  {len(report['invalid_typed_links'])}",
        f"Artifact presence:    {len(report['artifact_presence'])}",
        f"Unresolved link hubs: {len(report.get('unresolved_link_hubs', []))}",
        f"Drifted stubs:        {len(report.get('drifted_stubs', []))}",
        f"Cascade review:       {len(report.get('cascade_review', []))}",
        f"Schema-doc drift:     {len(report.get('schema_doc_consistency', []))}",
    ]
    drift = report["index_drift"]
    if drift.get("missing_index"):
        lines.append("Index:                MISSING (no index-*.md files found)")
    else:
        drift_count = len(drift["in_pages_not_index"]) + len(drift["in_index_not_pages"])
        lines.append(f"Index drift:          {drift_count}")

    overview_stale = report.get("overview_staleness")
    if overview_stale:
        lines.append(f"Overview staleness:   {overview_stale['reason']}")
    else:
        lines.append("Overview staleness:   fresh")

    if report["broken_links"]:
        lines.append("")
        lines.append("Broken links:")
        for item in report["broken_links"][:20]:
            lines.append(f"  {item['page']} → [[{item['target']}]]")

    if report["missing_frontmatter"]:
        lines.append("")
        lines.append("Missing frontmatter fields:")
        for item in report["missing_frontmatter"][:20]:
            lines.append(f"  {item['page']}: {', '.join(item['missing'])}")

    if report["single_page_categories"]:
        lines.append("")
        lines.append("Categories with a single page:")
        for item in report["single_page_categories"][:20]:
            lines.append(f"  {item['page_type']}/{item['category']} → {item['page']}")

    if report.get("unknown_category"):
        lines.append("")
        lines.append("Unknown categories (not in the authoritative list — see wiki/CATEGORIES.md):")
        for item in report["unknown_category"][:20]:
            lines.append(f"  {item['page']}: {item['category']}")

    if report.get("single_source_unverified"):
        lines.append("")
        lines.append("Single-source pages with confidence > 0.6 and no verify flag (review queue):")
        for item in report["single_source_unverified"][:20]:
            lines.append(f"  {item['page']} (conf={item['confidence']})")

    if report["long_summary"]:
        lines.append("")
        lines.append("Long or multi-sentence summaries:")
        for item in report["long_summary"][:20]:
            lines.append(f"  {item['page']}: {item['reason']}")

    if report["stale_source"]:
        lines.append("")
        lines.append("Source pages due a freshness poll (old, pollable, not polled recently) or missing captured:")
        for item in report["stale_source"][:20]:
            lines.append(f"  {item['page']}: {item['reason']}")

    if report.get("asymmetric_contradictions"):
        lines.append("")
        lines.append("Asymmetric contradictions (A says contradicts B, but B doesn't list A):")
        for item in report["asymmetric_contradictions"][:20]:
            lines.append(f"  {item['page']} → [[{item['missing_inverse']}]] (inverse missing)")

    if report.get("invalid_typed_links"):
        lines.append("")
        lines.append("Invalid typed wikilinks (contradicts:/supersedes:/superseded_by:):")
        for item in report["invalid_typed_links"][:20]:
            lines.append(f"  {item['page']} {item['field']}: [[{item['target']}]] does not exist")

    if report.get("artifact_presence"):
        lines.append("")
        lines.append("Pages without structural artifacts (in opted-in categories):")
        for item in report["artifact_presence"][:20]:
            lines.append(f"  {item['page']} ({item['category']})")

    if report.get("unresolved_link_hubs"):
        lines.append("")
        lines.append(f"Unresolved link hubs (slugs with >={UNRESOLVED_HUB_THRESHOLD} inbound wikilinks, no page — stub candidates for /wiki-stub):")
        for item in report["unresolved_link_hubs"][:20]:
            lines.append(f"  [[{item['slug']}]] ({item['inbound']} inbound)")

    if report.get("drifted_stubs"):
        lines.append("")
        lines.append("Drifted stubs (stub-prose markers without verify:true — backfill needed):")
        for item in report["drifted_stubs"][:20]:
            lines.append(f"  {item['page']} (matched: {item['marker']})")

    if report.get("duplicate_sources"):
        lines.append("")
        lines.append("Duplicate sources (same source_hash across multiple source pages):")
        for item in report["duplicate_sources"][:20]:
            lines.append(f"  hash {item['hash']}: {', '.join(item['pages'])}")

    if report.get("claim_id_issues"):
        lines.append("")
        lines.append("Claim-ID anchor issues (duplicate or malformed {#claim-<slug>}):")
        for item in report["claim_id_issues"][:20]:
            lines.append(f"  {item['page']}: {item['claim_id']} — {item['reason']}")

    if report.get("cascade_review"):
        lines.append("")
        lines.append("Cascade review (at-risk anchored claims → evidence-chain blast radius):")
        for item in report["cascade_review"][:20]:
            src = ", ".join(item["sources"]) or "unattributable"
            lines.append(
                f"  {item['page']} {{#{item['claim_id']}}} — {', '.join(item['at_risk'])}"
            )
            lines.append(f"    source ({item['provenance']}): {src}")
            for dep in item["dependents"]:
                anchored = ", ".join(f"{{#{c['claim_id']}}}" for c in dep["anchored_claims"])
                nudge = (
                    f"; +{dep['unanchored_ambiguous']} unanchored AMBIGUOUS (anchor for precise cascade)"
                    if dep["unanchored_ambiguous"]
                    else ""
                )
                lines.append(f"      depends: {dep['page']} [{anchored or 'page-level'}{nudge}]")

    if report.get("schema_doc_consistency"):
        lines.append("")
        lines.append("Schema-doc drift (AGENTS.md banner ↔ SCHEMA_CHANGELOG.md ↔ CLAUDE.md pointer):")
        for item in report["schema_doc_consistency"][:20]:
            lines.append(f"  {item['kind']}: {item['detail']}")

    return "\n".join(lines)


# === COMPACT OUTPUT: --summary / --only / --log-mechanical ===
# The full --json report is ~170 KB on a 680-page wiki, which the Bash tool
# truncates to a 2 KB preview; agents then dig through it call by call. The
# summary is the agent-facing default: counts for every check (a fixed key set,
# so telemetry rows are comparable), the first N items of each non-zero check,
# lint cadence state, and a category report that replaces reading index files.

REPORT_META_KEYS = frozenset({"wiki_root", "vault_dir", "total_pages", "checked_at"})
SMALL_CATEGORY_MAX = 2


def count_of(value) -> int:
    """Number of flagged items in one check's result."""
    if value is None:
        return 0
    if isinstance(value, list):
        return len(value)
    if isinstance(value, dict):
        lists = [v for v in value.values() if isinstance(v, list)]
        if lists or "missing_index" in value:  # index_drift shape
            return sum(len(v) for v in lists) + int(bool(value.get("missing_index")))
        return 1  # overview_staleness: a dict means "stale"
    return int(bool(value))


def report_counts(report: dict) -> dict:
    return {k: count_of(v) for k, v in report.items() if k not in REPORT_META_KEYS}


def lint_cadence(wiki_root: Path) -> dict:
    from drill_state import compute_lint_state
    log_path = wiki_root / "log.md"
    text = log_path.read_text(encoding="utf-8", errors="ignore") if log_path.is_file() else ""
    lint_counter, ingest_count = compute_lint_state(text)
    return {"ingest_count": ingest_count, "lint_counter": lint_counter, "full_lint_due": lint_counter >= 10}


def category_report(pages: dict) -> dict:
    by_cat: dict = {}
    for slug, info in pages.items():
        cat = info["frontmatter"].get("category") or "(none)"
        by_cat.setdefault(str(cat), []).append(slug)
    return {
        "counts": dict(sorted((c, len(v)) for c, v in by_cat.items())),
        "small": {c: sorted(v) for c, v in sorted(by_cat.items()) if len(v) <= SMALL_CATEGORY_MAX},
    }


def summarize_report(report: dict, wiki_root: Path, pages: dict, detail: int = 10,
                     only: list[str] | None = None) -> dict:
    counts = report_counts(report)
    out: dict = {
        "total_pages": report["total_pages"],
        **lint_cadence(wiki_root),
        "verdict": "clean" if not any(counts.values()) else "issues",
        "counts": counts,
        "details": {},
        "truncated": {},
    }
    keys = only if only else [k for k, n in counts.items() if n]
    for k in keys:
        if k not in counts:
            out.setdefault("unknown_checks", []).append(k)
            continue
        val = report[k]
        if isinstance(val, list) and not only and len(val) > detail:
            out["details"][k] = val[:detail]
            out["truncated"][k] = len(val) - detail
        else:
            out["details"][k] = val
    if not only:
        out["category_report"] = category_report(pages)
    return out


def log_mechanical(wiki_root: Path, report: dict, duration_ms: int, commit: str | None) -> int:
    import append_lint_log
    cad = lint_cadence(wiki_root)
    counts = report_counts(report)
    argv = [
        "--wiki", str(wiki_root), "--lint-type", "mechanical",
        "--ingest-count-at-run", str(cad["ingest_count"]),
        "--total-pages", str(report["total_pages"]),
        "--counts", json.dumps(counts),
        "--verdict", "clean" if not any(counts.values()) else "issues",
        "--semantic-pass-ran", "false",
        "--duration-ms", str(duration_ms),
    ]
    if commit:
        argv += ["--commit-hash", commit]
    return append_lint_log.main(argv)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("wiki_root", help="Path to the wiki root")
    parser.add_argument("--vault", default=None, help="Path to the vault/ directory (default: sibling of wiki root)")
    parser.add_argument("--json", action="store_true", help="Emit the full JSON report (large: ~170 KB at 680 pages)")
    parser.add_argument("--summary", action="store_true",
                        help="Compact JSON for agents: counts for every check, first N items of each non-zero check, "
                             "lint cadence, category report")
    parser.add_argument("--detail", type=int, default=5, help="Items per check in --summary (default 5)")
    parser.add_argument("--only", default=None,
                        help="Comma-separated checks: --summary shows these in full (and nothing else)")
    parser.add_argument("--log-mechanical", action="store_true",
                        help="Also append the mechanical lint_log.jsonl row (real duration, fixed counts key set); implies --summary")
    parser.add_argument("--commit", default=None, help="Commit hash to record with --log-mechanical")
    args = parser.parse_args(argv)

    wiki_root = Path(args.wiki_root).resolve()
    if not (wiki_root / "CLAUDE.md").is_file():
        print(f"error: {wiki_root} does not look like a wiki root (no CLAUDE.md)", file=sys.stderr)
        return 2

    vault_dir = Path(args.vault).resolve() if args.vault else None
    import time
    t0 = time.monotonic()
    pages = collect_pages(wiki_root)
    report = build_report(wiki_root, vault_dir, pages)
    duration_ms = int((time.monotonic() - t0) * 1000)
    if args.log_mechanical:
        rc = log_mechanical(wiki_root, report, duration_ms, args.commit)
        if rc != 0:
            return rc
        args.summary = True
    if args.summary or args.only:
        only = [c.strip() for c in args.only.split(",") if c.strip()] if args.only else None
        print(json.dumps(summarize_report(report, wiki_root, pages, args.detail, only), separators=(",", ":")))
    elif args.json:
        print(json.dumps(report, indent=2))
    else:
        print(render_human(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
