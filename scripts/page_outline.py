#!/usr/bin/env python3
"""Section outlines of large wiki pages, for targeted reads (script audit tail (a), s147).

Hub pages run 20–125K chars; an ingest that adds one `### From` subsection to
one should not read the whole page. This prints, per large page, the line
range and size of the frontmatter and of every H2 section, so the reader can
Read just the frontmatter plus the sections it will touch (`offset`/`limit`).
Pages under the size gate are named on one line as "read in full".

    python page_outline.py <wiki> <page> [<page> ...] [--min-chars N]

<page> is a slug (`natural-selection`) or a wiki-relative path
(`pages/concepts/natural-selection.md`). Default gate: 20000 chars (~p90 page).

Output (one call covers every page of an ingest):

    page_outline: 1 large (>= 20000 chars); read in full: lamarck-vs-darwin, gregor-mendel
    evolution  pages/concepts/evolution.md  126.1K chars, 738 lines
      1-45      frontmatter (2.1K)
      46-48     (intro) (0.1K)
      49-70     ## Definition (1.9K)
      186-531   ## Evidence (61.2K) [31 ###, last at 520]
      ...

Line numbers are 1-based and inclusive (Read offset = start, limit = end-start+1).
They describe the file as it is now: read every section you need before the
first Edit, since an Edit shifts the lines below it. Headings inside ``` fences
are ignored. An unresolvable page is reported and skipped (exit 0 still), so
one bad slug never blocks the outlines of the rest.
Exit codes: 0 = done; 1 = bad arguments / wiki not found.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

PAGE_TYPES = ("sources", "concepts", "entities", "comparisons", "syntheses")
DEFAULT_MIN_CHARS = 20000
FENCE_RE = re.compile(r"^\s*(```|~~~)")
H_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")


def resolve(wiki: Path, ref: str) -> Path | None:
    ref = ref.strip().strip('"').replace("\\", "/")
    ref = re.sub(r"^\[\[|\]\]$", "", ref)
    if ref.endswith(".md") or "/" in ref:
        rel = ref[len("wiki/"):] if ref.startswith("wiki/") else ref
        p = wiki / rel
        return p if p.is_file() else None
    hits = [wiki / "pages" / t / f"{ref}.md" for t in PAGE_TYPES]
    hits = [h for h in hits if h.is_file()]
    return hits[0] if len(hits) == 1 else None


def outline(text: str) -> list:
    """Return [(start, end, label, chars, sub_count, last_sub_line)], 1-based inclusive.

    Segments: frontmatter (if any), an untitled intro (H1 title and anything
    before the first H2), then one segment per H2. H3+ headings are counted
    under their H2; the line of the last one is kept as the usual append point.
    """
    lines = text.splitlines(keepends=True)
    n = len(lines)
    body_start = 0
    segs = []
    if lines and lines[0].rstrip("\r\n") == "---":
        for i in range(1, n):
            if lines[i].rstrip("\r\n") == "---":
                segs.append([1, i + 1, "frontmatter", 0, 0])
                body_start = i + 1
                break
    # (start_line, label) for each segment start in the body
    starts = [(body_start + 1, "(intro)")]
    sub = {}  # segment index -> list of H3+ lines
    in_fence = False
    for i in range(body_start, n):
        raw = lines[i].rstrip("\r\n")
        if FENCE_RE.match(raw):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = H_RE.match(raw)
        if not m:
            continue
        level = len(m.group(1))
        if level == 2:
            starts.append((i + 1, "## " + m.group(2)))
        elif level >= 3:
            sub.setdefault(len(starts) - 1, []).append(i + 1)
    for k, (s, label) in enumerate(starts):
        e = starts[k + 1][0] - 1 if k + 1 < len(starts) else n
        if e < s:
            continue
        subs = sub.get(k, [])
        segs.append([s, e, label, len(subs), subs[-1] if subs else 0])
    out = []
    for s, e, label, cnt, last in segs:
        chars = sum(len(x) for x in lines[s - 1:e])
        if label == "(intro)" and chars == 0:
            continue
        out.append((s, e, label, chars, cnt, last))
    return out


def k(chars: int) -> str:
    return f"{chars / 1000:.1f}K"


def render(rel: str, slug: str, text: str) -> list:
    rows = [f"{slug}  {rel}  {k(len(text))} chars, {len(text.splitlines())} lines"]
    for s, e, label, chars, cnt, last in outline(text):
        tail = f" [{cnt} ###, last at {last}]" if cnt else ""
        rows.append(f"  {f'{s}-{e}':<9} {label} ({k(chars)}){tail}")
    return rows


def main(argv: list) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("wiki")
    ap.add_argument("pages", nargs="+")
    ap.add_argument("--min-chars", type=int, default=DEFAULT_MIN_CHARS)
    a = ap.parse_args(argv)
    wiki = Path(a.wiki)
    if not (wiki / "pages").is_dir():
        print(f"page_outline: no pages/ under {wiki}", file=sys.stderr)
        return 1
    small, missing, blocks = [], [], []
    seen = set()
    for ref in a.pages:
        p = resolve(wiki, ref)
        if p is None:
            missing.append(ref)
            continue
        if p in seen:
            continue
        seen.add(p)
        text = p.read_text(encoding="utf-8")
        if len(text) < a.min_chars:
            small.append(p.stem)
        else:
            blocks.append(render(p.relative_to(wiki).as_posix(), p.stem, text))
    head = f"page_outline: {len(blocks)} large (>= {a.min_chars} chars)"
    if small:
        head += "; read in full: " + ", ".join(small)
    if missing:
        head += "; NOT FOUND: " + ", ".join(missing)
    print(head)
    for b in blocks:
        print("\n".join(b))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
