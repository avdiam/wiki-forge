#!/usr/bin/env python3
"""Crystallization: turn a synthesis page's atomic facts into reinforcements of
the existing concept/entity graph.

The 4th canonical wiki operation (Ingest → Query → Summarize → **Crystallize** →
Lint), Phase 2 build-set stream #2. A `/wiki-query` synthesis page is a new leaf
node; crystallization lifts the standalone facts it surfaced and *merges them
into the existing pages that were missing them* — so the synthesis becomes a
write-side reinforcer of the prior knowledge graph, not just another node.

Division of labour (mirrors the rest of the codebase: model judges, script
mechanizes):
  - The **model** (the `/wiki-crystallize` skill, main session) reads the
    synthesis narrative, lifts atomic standalone facts, and routes each to the
    best existing home page via the established discovery machinery (grep +
    hybrid_search). That judgment is not scriptable.
  - **This module** (no LLM) takes the model's `[{fact, target}]` list and
    mechanizes the provenance-bearing parts: trace-determined tag + `sources:`,
    a dedup check against the target page, a unique `{#claim-id}` anchor, and a
    ready-to-merge claim line. It emits a structured plan the skill surfaces at
    the HITL fan-out gate before any write.

Provenance is trace-determined (the payoff of the A1/A2/A3 claim bundle):
  - VERBATIM trace hit ⇒ the fact is directly attested in a specific source ⇒
    **EXTRACTED** (untagged — the implicit default per the claim-tag schema),
    `sources:` pinned to that source (∩ the synthesis page's own `sources:`, the
    session-107 S5 guard against a coincidental hit in an uncited file).
  - QUOTED: the whole fact has no verbatim home, but a quoted span inside it
    (`"…"` / `“…”`, ≥ 4 content words) does ⇒ still **EXTRACTED**, pinned the same
    way, and the row carries a `quote_line` (`> "<span>" — [[source]]`) the skill
    puts under the bullet, so `cascade_review` attributes the claim inline even
    though the fact's framing words keep it from tracing verbatim (s153 defect 2).
  - No verbatim home ⇒ the fact is synthesized across sources ⇒ **`*[INFERRED]*`**,
    `sources:` = per-fact evidence, never the synthesis's whole `sources:` union
    (s153 defect 1: unrelated vault files landed on the target). In order: the
    `sources` the coordinator passed for that fact, else the synthesis sources the
    fact fuzzy-traces into (content-word overlap ≥ 0.5), else none (the row is
    flagged `needs_sources`).

A merged fact gets a `{#claim-id}` anchor so the A3 `cascade_review` lint tracks
it from day one, except an INFERRED fact merged into a page that cites more than
one source: there no quote can pin it, so `cascade_review` would flag the anchor
`unattributable` (s153 defect 3). Those rows get no anchor (`claim_id: null`).

Routing is **merge-or-create** (v2). A fact with no existing home may carry a
`new_page` proposal; the planner lets it through as `create` only when it meets
the schema's new-page bar (> 3 sentences about the subject in one of the fact's
sources; for an entity, a verbatim quote naming it). Anything else is `unhomed`:
reported, never created. The skill's gate shows each new page as its own row.

**Novelty** (`--novelty`, v2) decides whether `/wiki-query` offers to crystallize
a page it just filed. It counts what the synthesis holds that no concept, entity
or comparison page does: `*[INFERRED]*` claims below 0.75 content-word overlap
with every line of those pages, plus quotes that are verbatim in the synthesis's
own sources. No model call, no writes. Calibrated in s164 by replaying all 27
filed syntheses at their filing commits: the three real v1 runs scored 5, 3 and 2.

Library first: `build_plan` and `novelty` are the API; `main()` is the thin CLI
the skills call.

Usage:
    python crystallize.py <wiki-root> <synthesis-slug> --novelty [--vault DIR] [--json]
    python crystallize.py <wiki-root> <synthesis-slug> --facts-json FILE [--vault DIR] [--json]
    # FILE (or - for stdin) is a JSON list of
    #   {"fact": "...", "target": "slug-or-null", "sources": ["source-slug", ...],
    #    "new_page": {"slug": "...", "title": "...", "type": "concept|entity",
    #                 "terms": ["other name", ...]}}
    # `sources` is optional: the evidence for a fact that turns out INFERRED.
    # `new_page` is optional and only read when `target` is null.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

import trace_claim

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")


# `{#claim-<slug>}` anchor (A2). Mirrors lint_wiki.CLAIM_ID_RE / cascade_claim's
# copy — kept local so the module has no lint_wiki import dependency.
CLAIM_ID_RE = re.compile(r"\{#(claim-[a-z0-9-]+)\}")
_WORD = re.compile(r"[a-z0-9]+")
# Function words dropped when minting a claim-id slug, so `claim-<slug>` keys off
# the fact's content, not its connective tissue. Small by design — a crude filter,
# not a maintained stoplist (same philosophy as trace_claim.content_words).
_SLUG_STOP = frozenset(
    "a an the is are was were be been being of to in on at by for with from "
    "and or but as that this these those it its their his her they them we our "
    "has have had do does did can will would should could may might must not "
    "into over under than then so such which who whom whose what when where".split()
)
_MAX_SLUG_TOKENS = 5
_INFERRED_TAG = "*[INFERRED]*"
# A quoted span inside a fact: straight or curly double quotes. Single quotes are
# left alone (apostrophes would split spans mid-word).
_QUOTED_SPAN_RE = re.compile(r'"([^"]+)"|“([^”]+)”')
# A quoted span must carry this many content words (trace_claim.content_words) to
# be traced on its own: a quoted term ("cockpit") is a label, not evidence.
_MIN_QUOTE_WORDS = 4
# Trailing punctuation a fact puts inside its closing quote ("…everything.") that
# the source may not have at that point.
_SPAN_TRIM = " \t.,;:!?…"
# Fuzzy evidence floor for an INFERRED fact's per-fact sources: the share of the
# fact's content words a paragraph of a synthesis source must contain. Same floor
# as trace_claim's fuzzy tier.
_EVIDENCE_MIN_SCORE = 0.5
# Trace every vault hit, not just the first 5, so the ∩-synthesis-sources step
# sees all of them.
_TRACE_ALL = 10_000

# Page types that can hold a crystallized fact.
HOME_TYPES = ("concepts", "entities", "comparisons")
NEW_PAGE_DIRS = {"concept": "concepts", "entity": "entities"}
# Schema new-page bar: MORE than this many sentences about the subject in one source.
_NEW_PAGE_SENTENCES = 3
_SLUG_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")

# Novelty score at which /wiki-query offers to crystallize.
NOVELTY_PROMPT_MIN = 2
# An INFERRED claim is already on the wiki when one line of a home page holds this
# share of its content words.
_NOVEL_OVERLAP = 0.75
_MIN_CLAIM_WORDS = 5
# Snapshots that re-runs overwrite: never prompted for (a manual run is still fine).
SNAPSHOT_SUBTYPES = frozenset({"coverage-report", "gap-report"})
_INFERRED_RE = re.compile(r"\*\[INFERRED\]\*")
_WIKILINK_RE = re.compile(r"\[\[[^\]]+\]\]")
_HEADING_RE = re.compile(r"^(#+)\s*(.*)")
# Synthesis sections about the page itself, not its subject.
_META_SECTION_RE = re.compile(
    r"^(sources consulted|confidence|question|structural footprint|coverage gaps)\b", re.I)


def source_slugs(frontmatter: dict) -> set[str]:
    """Slugs (filename stems) of a page's `sources:` frontmatter entries.

    `sources:` carries project-root paths (`vault/Web Articles/<slug>.md`); the
    stem is the stable identity that matches `trace`'s `slug` field. (Same helper
    as `cascade_claim.source_slugs`, re-derived here to avoid the cross-import.)
    """
    srcs = frontmatter.get("sources") or []
    if not isinstance(srcs, list):
        return set()
    return {Path(s).stem for s in srcs if isinstance(s, str) and s.strip()}


def source_paths(frontmatter: dict) -> list[str]:
    """The raw `sources:` path strings, order-preserved, blanks dropped."""
    srcs = frontmatter.get("sources") or []
    if not isinstance(srcs, list):
        return []
    return [s for s in srcs if isinstance(s, str) and s.strip()]


def slugify_claim(fact: str, taken: set[str]) -> str:
    """Mint a unique `claim-<slug>` from a fact's content words.

    Takes the first few content tokens (stopwords + sub-3-char words dropped),
    joins them, prefixes `claim-`, and disambiguates against `taken` by appending
    `-2`, `-3`, … so per-page uniqueness (the `claim_id_issues` lint contract) holds.
    """
    toks = [w for w in _WORD.findall(fact.lower()) if len(w) >= 3 and w not in _SLUG_STOP]
    stem = "-".join(toks[:_MAX_SLUG_TOKENS]) or "fact"
    base = f"claim-{stem}"
    cid = base
    n = 2
    while cid in taken:
        cid = f"{base}-{n}"
        n += 1
    return cid


def is_present(fact: str, target_body: str) -> bool:
    """True if `fact` already appears on the target page (normalized substring).

    Reuses `trace_claim.normalize` (lowercase, strip md noise, fold number-words,
    collapse whitespace) symmetrically, so a cosmetically-reformatted restatement
    of the fact is still caught and not merged as a duplicate.

    A quoted span inside the fact (see `quoted_spans`) that is already on the page
    also counts: the page quotes the same passage, and only the fact's framing
    words are new (s156: a reworded Glukhov quote passed the whole-fact check).
    """
    body = trace_claim.normalize(target_body)
    if trace_claim.normalize(fact) in body:
        return True
    return any(trace_claim.normalize(span) in body for span in quoted_spans(fact))


def quoted_spans(fact: str) -> list[str]:
    """Quoted spans inside `fact` worth tracing on their own, longest first.

    Trailing punctuation inside the closing quote is trimmed; spans under
    `_MIN_QUOTE_WORDS` content words are dropped.
    """
    spans = []
    for m in _QUOTED_SPAN_RE.finditer(fact):
        span = (m.group(1) or m.group(2) or "").strip(_SPAN_TRIM)
        if len(trace_claim.content_words(span)) >= _MIN_QUOTE_WORDS:
            spans.append(span)
    return sorted(set(spans), key=len, reverse=True)


def _pin(results: list[dict], syn_slugs: set[str]) -> list[str]:
    """Vault paths of the matched files, ∩ the synthesis sources (the S5 guard);
    the whole matched set when none of them is cited."""
    matched = {(r["slug"], r["file"]) for r in results}
    pinned = [(s, f) for (s, f) in matched if s in syn_slugs] or list(matched)
    return sorted({f"vault/{f}" for (_s, f) in pinned})


def resolve_sources(
    specs: list, synthesis_fm: dict, vault_root: Path | None
) -> tuple[list[str], list[str]]:
    """Resolve coordinator-passed per-fact sources to vault paths.

    Each spec is a vault path (`vault/…/x.md`) or a bare slug (a source page's
    slug is its vault file stem). A slug resolves against the synthesis's own
    `sources:` first, then by filename anywhere in the vault. Returns
    `(paths, unresolved)`.
    """
    by_slug = {Path(p).stem: p for p in source_paths(synthesis_fm)}
    paths: list[str] = []
    unresolved: list[str] = []
    for spec in specs:
        if not isinstance(spec, str) or not spec.strip():
            continue
        spec = spec.strip().strip("[]")
        if spec.startswith("vault/"):
            if vault_root is None or (vault_root / spec[len("vault/"):]).is_file():
                paths.append(spec)
            else:
                unresolved.append(spec)
            continue
        slug = Path(spec).stem
        if slug in by_slug:
            paths.append(by_slug[slug])
            continue
        hit = None
        if vault_root is not None and vault_root.is_dir():
            for rel, _path in trace_claim.iter_vault_files(vault_root):
                if rel.stem == slug:
                    hit = f"vault/{rel.as_posix()}"
                    break
        if hit:
            paths.append(hit)
        else:
            unresolved.append(spec)
    return sorted(set(paths)), unresolved


def attribute_fact(
    fact: str,
    vault_root: Path | None,
    synthesis_fm: dict,
    fact_sources: list | None = None,
) -> dict:
    """Trace-determine a fact's tag + `sources:`.

    Returns `{tag, sources, provenance, source_basis, quote?, quote_source?,
    unresolved_sources?}` where `tag` is "" (EXTRACTED, implicit) or
    "*[INFERRED]*", `sources` is a list of vault path strings, `provenance` is
    `verbatim` / `quoted` / `synthesized`, and `source_basis` says where the
    sources came from: `trace` (verbatim/quoted), `coordinator` (the per-fact
    `fact_sources`), `fuzzy-evidence` (synthesis sources the fact fuzzy-traces
    into) or `none`.
    """
    syn_slugs = source_slugs(synthesis_fm)
    res = None
    if vault_root is not None and vault_root.is_dir() and fact.strip():
        res = trace_claim.trace(vault_root, fact, max_results=_TRACE_ALL)
        if res["match_type"] == "verbatim":
            return {"tag": "", "sources": _pin(res["results"], syn_slugs),
                    "provenance": "verbatim", "source_basis": "trace"}
        for span in quoted_spans(fact):
            qres = trace_claim.trace(vault_root, span, max_results=_TRACE_ALL)
            if qres["match_type"] == "verbatim":
                paths = _pin(qres["results"], syn_slugs)
                return {"tag": "", "sources": paths, "provenance": "quoted",
                        "source_basis": "trace", "quote": span,
                        "quote_source": Path(paths[0]).stem}

    # No verbatim home: synthesized. Per-fact evidence, never the whole union.
    out = {"tag": _INFERRED_TAG, "provenance": "synthesized"}
    if fact_sources:
        paths, unresolved = resolve_sources(fact_sources, synthesis_fm, vault_root)
        out.update(sources=paths, source_basis="coordinator")
        if unresolved:
            out["unresolved_sources"] = unresolved
        return out
    if res is not None and res["match_type"] == "fuzzy":
        evidence = sorted({
            f"vault/{r['file']}" for r in res["results"]
            if r["slug"] in syn_slugs and r["score"] >= _EVIDENCE_MIN_SCORE
        })
        if evidence:
            out.update(sources=evidence, source_basis="fuzzy-evidence")
            return out
    out.update(sources=[], source_basis="none")
    return out


def make_claim_line(fact: str, tag: str, claim_id: str | None) -> str:
    """Format a merge-ready bullet: `- <fact> [*[INFERRED]*] [{#claim-id}]`.

    Tag (when present) sits after the fact and before the anchor, separated by
    single spaces — the order the claim-tag schema and `trace_claim` expect.
    `claim_id=None` emits no anchor.
    """
    fact = fact.strip()
    pieces = ["- ", fact]
    if tag:
        pieces.append(f" {tag}")
    if claim_id:
        pieces.append(f" {{#{claim_id}}}")
    return "".join(pieces)


def make_quote_line(quote: str, source_slug: str) -> str:
    """The inline-attribution blockquote that goes directly under a quoted
    fact's bullet: `  > "<quote>" — [[source]]` (cascade_claim.ATTRIB_RE form)."""
    return f'  > "{quote}" — [[{source_slug}]]'


def strip_frontmatter(text: str) -> str:
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            return text[end + 4:]
    return text


def read_source(path: str, vault_root: Path | None) -> str:
    """Body of a `vault/…` source, or "" when it can't be read."""
    if vault_root is None or not path.startswith("vault/"):
        return ""
    try:
        text = (vault_root / path[len("vault/"):]).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return strip_frontmatter(text)


def _synthesis_lines(body: str):
    """Content lines of a synthesis body, minus the sections about the page itself."""
    skip_level = 0
    for line in strip_frontmatter(body).splitlines():
        m = _HEADING_RE.match(line)
        if m:
            level = len(m.group(1))
            if skip_level and level > skip_level:
                continue
            skip_level = level if _META_SECTION_RE.match(m.group(2).strip()) else 0
            continue
        line = line.strip()
        if line and not skip_level:
            yield line


def novelty(pages: dict, vault_root: Path | None, synthesis_slug: str) -> dict:
    """Score how much a filed synthesis holds that its possible home pages don't.

    Returns `{synthesis_slug, subtype, eligible, score, threshold, prompt,
    novel_inferred: [{claim, overlap}], novel_quotes: [str]}`. `prompt` is the
    decision: eligible (not a snapshot subtype) and score >= NOVELTY_PROMPT_MIN.
    """
    if synthesis_slug not in pages:
        raise KeyError(f"synthesis page not found in wiki: {synthesis_slug}")
    syn = pages[synthesis_slug]
    lines = list(_synthesis_lines(syn["body"]))
    homes = [p["body"] for p in pages.values() if p["type"] in HOME_TYPES]

    claims: list[str] = []
    for line in lines:
        for piece in _INFERRED_RE.split(line)[:-1]:
            claim = _SENTENCE_SPLIT.split(piece.strip())[-1]
            claim = re.sub(r"^(?:[-*+]|\d+\.)\s+", "", claim)
            if claim not in claims:
                claims.append(claim)
    index: dict = defaultdict(list)
    if claims:
        n = 0
        for body in homes:
            for home_line in body.splitlines():
                for word in trace_claim.content_words(home_line):
                    index[word].append(n)
                n += 1
    inferred: list[dict] = []
    for claim in claims:
        words = trace_claim.content_words(_WIKILINK_RE.sub("", claim))
        if len(words) < _MIN_CLAIM_WORDS:
            continue
        hits: dict = defaultdict(int)
        for word in words:
            for i in index.get(word, ()):
                hits[i] += 1
        overlap = max(hits.values(), default=0) / len(words)
        if overlap < _NOVEL_OVERLAP:
            inferred.append({"claim": claim, "overlap": round(overlap, 2)})

    quotes: list[str] = []
    spans = {trace_claim.normalize(s): s for line in lines for s in quoted_spans(line)}
    if spans:
        sources = [trace_claim.normalize(read_source(p, vault_root))
                   for p in source_paths(syn["frontmatter"])]
        attested = {k: s for k, s in spans.items() if any(k in src for src in sources)}
        if attested:
            home_norm = [trace_claim.normalize(b) for b in homes]
            quotes = [s for k, s in attested.items() if not any(k in b for b in home_norm)]

    subtype = syn["frontmatter"].get("subtype") or None
    eligible = subtype not in SNAPSHOT_SUBTYPES
    score = len(inferred) + len(quotes)
    return {
        "synthesis_slug": synthesis_slug,
        "subtype": subtype,
        "eligible": eligible,
        "score": score,
        "threshold": NOVELTY_PROMPT_MIN,
        "prompt": eligible and score >= NOVELTY_PROMPT_MIN,
        "novel_inferred": inferred,
        "novel_quotes": quotes,
    }


def check_new_page(spec: dict, sources: list[str], vault_root: Path | None) -> dict:
    """Test a proposed page against the schema's new-page bar.

    `coverage` counts, per source, the sentences that name the subject (title or
    one of `terms`); the best source must have more than `_NEW_PAGE_SENTENCES`. An
    entity also needs a sentence with its title in it (`name_quote`), because new
    entity pages must carry one verbatim. Whether that coverage is *unique* and the
    page is worth having stays with the model and the user.

    Returns `{ok, reason?, coverage, name_quote?, name_quote_source?}`.
    """
    slug, title, kind = (str(spec.get(k) or "").strip() for k in ("slug", "title", "type"))
    if not _SLUG_RE.fullmatch(slug) or not title or kind not in NEW_PAGE_DIRS:
        return {"ok": False, "coverage": {},
                "reason": "new_page needs a kebab-case slug, a title and type concept|entity"}
    extra = spec.get("terms") or []
    names = [title] + [t for t in extra if isinstance(t, str) and t.strip()]
    patterns = [re.compile(r"(?<!\w)" + re.escape(trace_claim.normalize(n)) + r"(?!\w)") for n in names]
    coverage: dict = {}
    quote = quote_source = None
    for path in sources:
        count = 0
        for _line, para in trace_claim.iter_paragraphs(read_source(path, vault_root)):
            for sentence in _SENTENCE_SPLIT.split(" ".join(para.split())):
                norm = trace_claim.normalize(sentence)
                if any(p.search(norm) for p in patterns):
                    count += 1
                    if (quote is None and patterns[0].search(norm)
                            and not sentence.startswith(("#", "|", "!"))
                            and len(trace_claim.content_words(sentence)) >= _MIN_QUOTE_WORDS):
                        quote, quote_source = sentence.lstrip("->* "), Path(path).stem
        coverage[path] = count
    out: dict = {"ok": True, "coverage": coverage}
    if quote:
        out.update(name_quote=quote, name_quote_source=quote_source)
    best = max(coverage.values(), default=0)
    if best <= _NEW_PAGE_SENTENCES:
        out.update(ok=False, reason=f"thin coverage: {best} sentence(s) about it in its best "
                                    f"source, more than {_NEW_PAGE_SENTENCES} needed")
    elif kind == "entity" and not quote:
        out.update(ok=False, reason="no verbatim sentence names the entity")
    return out


def build_plan(
    facts: list[dict], pages: dict, vault_root: Path | None, synthesis_slug: str
) -> dict:
    """Mechanize a crystallization merge plan from the model's extracted facts.

    `facts` is `[{"fact": str, "target": slug-or-None, "sources"?: [path-or-slug],
    "new_page"?: {slug, title, type, terms?}}, …]` (the model's lift + route;
    `sources` is the optional per-fact evidence for a fact that turns out INFERRED,
    `new_page` a proposal for a fact with no home). Returns a plan dict whose `rows` carry per-fact
    merge instructions and a `summary` of status counts, ready for the skill's
    HITL fan-out gate.

    Status per row:
      - `merge`           — new fact with a home; carries tag, sources, claim_id
                            (null = no anchor), claim_line, and quote_line for a
                            `quoted` fact.
      - `create`          — no home, and its `new_page` clears the new-page bar; same
                            fields as `merge`. `new_pages` lists each page once.
      - `already_present` — the home page already states it (dedup); skipped.
      - `unhomed`         — no home and no page that clears the bar; reported only
                            (`note` says why a proposed page was refused).
    """
    if synthesis_slug not in pages:
        raise KeyError(f"synthesis page not found in wiki: {synthesis_slug}")
    syn_info = pages[synthesis_slug]
    syn_fm = syn_info["frontmatter"]

    rows: list[dict] = []
    # Each target's `sources:` after every merge this run lands: decides which
    # INFERRED merges may carry an anchor (pass 2).
    final_sources: dict[str, set[str]] = {}
    proposed: dict[str, dict] = {}  # new-page slug → its first spec
    for entry in facts:
        fact = (entry.get("fact") or "").strip()
        target = entry.get("target") or None
        row: dict = {"fact": fact, "target_slug": target}

        if not fact:
            row["status"] = "unhomed"
            row["note"] = "empty fact text"
            rows.append(row)
            continue
        spec = entry.get("new_page")
        spec = spec if not target and isinstance(spec, dict) else None
        if spec and spec.get("slug") in pages:
            # The "new" page exists after all: an ordinary merge.
            target, spec = spec["slug"], None
            row["target_slug"] = target
            row["note"] = "proposed page already exists; merging"
        if spec is None and (not target or target not in pages):
            row["status"] = "unhomed"
            rows.append(row)
            continue
        if spec is None:
            target_info = pages[target]
            row["target_path"] = target_info["path"]
            if is_present(fact, target_info["body"]):
                row["status"] = "already_present"
                rows.append(row)
                continue
            existing_src = set(source_paths(target_info["frontmatter"]))
        else:
            existing_src = set()

        attr = attribute_fact(fact, vault_root, syn_fm, entry.get("sources"))
        if spec is not None:
            check = check_new_page(spec, attr["sources"], vault_root)
            if not check["ok"]:
                row.update(status="unhomed", note=check["reason"], coverage=check["coverage"])
                rows.append(row)
                continue
            target = spec["slug"].strip()
            first = proposed.setdefault(target, {
                "slug": target, "title": spec["title"].strip(), "type": spec["type"].strip(),
                "path": f"pages/{NEW_PAGE_DIRS[spec['type'].strip()]}/{target}.md",
                "coverage": {}, "facts": 0})
            first["coverage"].update(check["coverage"])
            first["facts"] += 1
            for key in ("name_quote", "name_quote_source"):
                if key in check:
                    first.setdefault(key, check[key])
            row["target_slug"] = target
            row["target_path"] = first["path"]
        row.update(
            {
                "status": "merge" if spec is None else "create",
                "tag": attr["tag"],
                "provenance": attr["provenance"],
                "source_basis": attr["source_basis"],
                "sources": attr["sources"],
                "sources_to_add": [s for s in attr["sources"] if s not in existing_src],
            }
        )
        if attr["source_basis"] == "none":
            row["needs_sources"] = True
        if "unresolved_sources" in attr:
            row["unresolved_sources"] = attr["unresolved_sources"]
        if attr["provenance"] == "quoted":
            row["quote"] = attr["quote"]
            row["quote_line"] = make_quote_line(attr["quote"], attr["quote_source"])
        final_sources.setdefault(target, existing_src).update(row["sources_to_add"])
        rows.append(row)

    # Pass 2: anchors. Per-page claim-id ledger, seeded from each page's existing
    # anchors so minted IDs never collide with what's already on the page, and
    # accumulated across this run so two facts routed to the same page don't
    # collide with each other.
    taken: dict[str, set[str]] = {}
    for row in rows:
        if row["status"] not in ("merge", "create"):
            continue
        target = row["target_slug"]
        if row["tag"] == _INFERRED_TAG and len(final_sources[target]) > 1:
            row["claim_id"] = None
            row["anchor_note"] = (
                "INFERRED on a multi-source page with no quote: an anchor would "
                "be flagged unattributable by cascade_review"
            )
        else:
            page_taken = taken.setdefault(
                target, set(CLAIM_ID_RE.findall(pages[target]["body"] if target in pages else ""))
            )
            row["claim_id"] = slugify_claim(row["fact"], page_taken)
            page_taken.add(row["claim_id"])
        row["claim_line"] = make_claim_line(row["fact"], row["tag"], row["claim_id"])

    for slug, page in proposed.items():
        page["sources"] = sorted(final_sources[slug])
        # Schema: a one-source page needs verify: true / confidence <= 0.6.
        page["single_source"] = len(page["sources"]) == 1

    summary = {
        "merge": sum(1 for r in rows if r["status"] == "merge"),
        "create": sum(1 for r in rows if r["status"] == "create"),
        "already_present": sum(1 for r in rows if r["status"] == "already_present"),
        "unhomed": sum(1 for r in rows if r["status"] == "unhomed"),
        "total": len(rows),
    }
    return {
        "synthesis_slug": synthesis_slug,
        "synthesis_path": syn_info["path"],
        "rows": rows,
        "new_pages": list(proposed.values()),
        "summary": summary,
    }


# ---------- CLI ----------
def _read_facts(spec: str) -> list[dict]:
    raw = sys.stdin.read() if spec == "-" else Path(spec).read_text(encoding="utf-8")
    data = json.loads(raw)
    if not isinstance(data, list):
        raise ValueError("facts JSON must be a list of {fact, target} objects")
    return data


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Crystallization merge planner and novelty score.")
    parser.add_argument("wiki_root", type=Path)
    parser.add_argument("synthesis_slug")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--facts-json", help="JSON file of [{fact,target}], or - for stdin")
    mode.add_argument("--novelty", action="store_true",
                      help="Score what the synthesis holds that no concept/entity/comparison page does")
    parser.add_argument("--vault", type=Path, default=None)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    wiki_root = args.wiki_root.resolve()
    if not (wiki_root / "CLAUDE.md").is_file():
        print(f"error: {wiki_root} is not a wiki root (no CLAUDE.md)", file=sys.stderr)
        return 2
    vault_root = args.vault.resolve() if args.vault else (wiki_root.parent / "vault")
    if not vault_root.is_dir():
        vault_root = None

    facts = []
    if not args.novelty:
        try:
            facts = _read_facts(args.facts_json)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            print(f"error: cannot read facts JSON: {exc}", file=sys.stderr)
            return 2

    import lint_wiki  # lazy — only the CLI needs collect_pages

    pages = lint_wiki.collect_pages(wiki_root)
    if args.novelty:
        try:
            result = novelty(pages, vault_root, args.synthesis_slug)
        except KeyError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        if args.json:
            print(json.dumps(result, indent=2, ensure_ascii=False))
            return 0
        print(f"Novelty {result['score']} (prompt at {result['threshold']}): "
              f"{'offer to crystallize' if result['prompt'] else 'no prompt'}"
              + ("" if result["eligible"] else f" ({result['subtype']} is a snapshot)"))
        for c in result["novel_inferred"]:
            print(f"  [inferred, overlap {c['overlap']}] {c['claim']}")
        for q in result["novel_quotes"]:
            print(f'  [quote] "{q}"')
        return 0
    try:
        plan = build_plan(facts, pages, vault_root, args.synthesis_slug)
    except KeyError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(plan, indent=2))
        return 0

    s = plan["summary"]
    print(f"Crystallize {plan['synthesis_path']} → {s['merge']} merge / {s['create']} create / "
          f"{s['already_present']} already-present / {s['unhomed']} unhomed")
    print()
    for page in plan["new_pages"]:
        print(f"  [new page] {page['path']} ({page['facts']} fact(s), "
              f"{len(page['sources'])} source(s))")
    for r in plan["rows"]:
        if r["status"] in ("merge", "create"):
            print(f"  [{r['status']} → {r['target_slug']}] ({r['provenance']}, "
                  f"sources: {r['source_basis']})")
            print(f"    {r['claim_line']}")
            if r.get("quote_line"):
                print(f"    {r['quote_line']}")
            if r["sources_to_add"]:
                print(f"    +sources: {', '.join(r['sources_to_add'])}")
            if r.get("needs_sources"):
                print("    ! no per-fact evidence found: pass `sources` for this fact")
            if r.get("unresolved_sources"):
                print(f"    ! unresolved sources: {', '.join(r['unresolved_sources'])}")
            if r.get("anchor_note"):
                print(f"    (no anchor: {r['anchor_note']})")
        elif r["status"] == "already_present":
            print(f"  [already on {r['target_slug']}] {r['fact'][:70]}")
        else:
            print(f"  [unhomed] {r['fact'][:70]}" + (f" ({r['note']})" if r.get("note") else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
