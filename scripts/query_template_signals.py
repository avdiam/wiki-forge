#!/usr/bin/env python3
"""Ranked signal briefs for the /wiki-query `gaps` and `debate` templates.

Hybrid search can't find what is missing, and it doesn't rank disagreements,
so these two templates get their read set from the wiki's own structure. One
small JSON brief stands in for piping full lint/graph reports into the
session: each list is ranked and capped.

    python query_template_signals.py <wiki> gaps   [--top N]
    python query_template_signals.py <wiki> debate [--top N] [--slugs a,b,c]

**gaps** (wiki-wide):
- `load_bearing_thin`: concept/entity/comparison/synthesis pages that many
  pages link to but that rest on thin evidence (≤ 1 source, `verify: true`,
  or confidence < 0.5), ranked by inbound links.
- `thin_categories`: authoritative categories (CATEGORIES.md) with ≤ 2
  non-source pages, with their page count and summed inbound links.
- `weak_queries`: the lowest-scoring past /wiki-query and /wiki-summarize
  questions (`top_score` < 0.5), i.e. real demand the wiki answered poorly.

**debate** (wiki-wide, or scoped with `--slugs` from a hybrid search):
- `typed_pairs`: `contradicts:` pairs, callout-bearing first, then by summed
  inbound links.
- `callout_pages`: pages carrying a `Contradiction Detected` callout (a
  blockquote line, not prose that names the callout), with the excerpt,
  ranked by inbound links.
`--slugs` keeps a pair when either side is in the set, and a callout page when
it is in the set.

Exit codes: 0 = done; 1 = bad arguments / wiki not found.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import list_contradictions as lc  # noqa: E402
from lint_wiki import collect_pages, find_wikilinks, load_authoritative_categories  # noqa: E402

SYNTH_TYPES = ("concepts", "entities", "comparisons", "syntheses")
WEAK_SCORE = 0.5
THIN_CATEGORY_MAX = 2
QUERY_CHARS = 160
# A real callout opens a blockquote line; prose that merely names the callout
# (e.g. a page explaining the contradiction rule) must not count.
CALLOUT_LINE_RE = re.compile(r"(?m)^>\s*\[!WARNING\][^\n]*Contradiction")


def inbound_counts(pages: dict) -> Counter:
    """Inbound wikilinks per slug: one per distinct linking page, no self-links."""
    counts: Counter = Counter()
    for slug, info in pages.items():
        for target in set(find_wikilinks(info["body"])):
            if target != slug and target in pages:
                counts[target] += 1
    return counts


def _source_count(fm: dict) -> int:
    sources = fm.get("sources")
    if not isinstance(sources, list):
        return 0
    return len([s for s in sources if isinstance(s, str) and s.strip()])


def _confidence(fm: dict) -> float | None:
    try:
        return float(fm.get("confidence"))
    except (TypeError, ValueError):
        return None


def gaps(wiki: Path, pages: dict, inbound: Counter, top: int) -> dict:
    thin: list[dict] = []
    for slug, info in pages.items():
        if info["type"] not in SYNTH_TYPES:
            continue
        fm = info["frontmatter"]
        reasons = []
        n_src = _source_count(fm)
        if n_src <= 1:
            reasons.append(f"{n_src} source" if n_src == 1 else "no sources")
        if str(fm.get("verify", "")).lower() == "true":
            reasons.append("verify flag")
        conf = _confidence(fm)
        if conf is not None and conf < 0.5:
            reasons.append(f"confidence {conf}")
        if reasons and inbound[slug]:
            thin.append({"slug": slug, "type": info["type"], "category": fm.get("category"),
                         "inbound": inbound[slug], "why_thin": reasons})
    thin.sort(key=lambda r: (-r["inbound"], r["slug"]))

    by_cat: dict[str, list[str]] = {c: [] for c in load_authoritative_categories(wiki)}
    for slug, info in pages.items():
        cat = info["frontmatter"].get("category")
        if info["type"] in SYNTH_TYPES and cat in by_cat:
            by_cat[cat].append(slug)
    thin_cats = [
        {"category": cat, "pages": len(slugs), "inbound": sum(inbound[s] for s in slugs),
         "slugs": sorted(slugs)}
        for cat, slugs in by_cat.items() if len(slugs) <= THIN_CATEGORY_MAX
    ]
    thin_cats.sort(key=lambda r: (r["pages"], -r["inbound"], r["category"]))

    return {
        "template": "gaps",
        "pages_total": len(pages),
        "load_bearing_thin": thin[:top],
        "load_bearing_thin_total": len(thin),
        "thin_categories": thin_cats[:top],
        "weak_queries": weak_queries(wiki, top),
    }


def weak_queries(wiki: Path, top: int) -> list[dict]:
    log = wiki / ".meta" / "query_log.jsonl"
    if not log.is_file():
        return []
    rows = []
    for line in log.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        score = row.get("top_score")
        if row.get("query_skill") in (None, "query", "summarize") and isinstance(score, (int, float)) \
                and score < WEAK_SCORE:
            rows.append({"query": (row.get("query") or "")[:QUERY_CHARS], "top_score": score,
                         "date": (row.get("timestamp") or "")[:10]})
    rows.sort(key=lambda r: r["top_score"])
    return rows[:top]


def debate(wiki: Path, pages: dict, inbound: Counter, top: int, scope: set[str] | None) -> dict:
    lc_pages = lc._read_pages(wiki)
    pairs = []
    for p in lc._collect_pairs(lc_pages):
        a, b = p["pair_a_slug"], p["pair_b_slug"]
        if scope is not None and a not in scope and b not in scope:
            continue
        pairs.append({"pair": [a, b], "types": [p["pair_a_type"], p["pair_b_type"]],
                      "inbound": inbound[a] + inbound[b], "callout": p["callout_excerpt"]})
    pairs.sort(key=lambda r: (r["callout"] is None, -r["inbound"], r["pair"]))

    callouts = []
    for slug, info in lc_pages.items():
        if not info["callout"] or (scope is not None and slug not in scope):
            continue
        if slug in pages and not CALLOUT_LINE_RE.search(pages[slug]["body"]):
            continue
        callouts.append({"slug": slug, "type": info["type"], "inbound": inbound[slug],
                         "callout": info["callout"]})
    callouts.sort(key=lambda r: (-r["inbound"], r["slug"]))

    return {
        "template": "debate",
        "scope": "wiki" if scope is None else f"{len(scope)} slugs",
        "typed_pairs": pairs[:top],
        "typed_pairs_total": len(pairs),
        "callout_pages": callouts[:top],
        "callout_pages_total": len(callouts),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("wiki", help="Wiki root (contains CATEGORIES.md and pages/)")
    ap.add_argument("template", choices=["gaps", "debate"])
    ap.add_argument("--top", type=int, default=10, help="Cap per list (default 10)")
    ap.add_argument("--slugs", default=None, help="debate only: comma-separated scope slugs")
    args = ap.parse_args(argv)

    wiki = Path(args.wiki)
    if not (wiki / "pages").is_dir():
        print(f"error: {wiki} has no pages/ dir", file=sys.stderr)
        return 1
    if args.slugs and args.template != "debate":
        print("error: --slugs applies to debate only", file=sys.stderr)
        return 1

    pages = collect_pages(wiki)
    inbound = inbound_counts(pages)
    if args.template == "gaps":
        out = gaps(wiki, pages, inbound, args.top)
    else:
        scope = {s.strip() for s in args.slugs.split(",") if s.strip()} if args.slugs else None
        out = debate(wiki, pages, inbound, args.top, scope)
    print(json.dumps(out, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
