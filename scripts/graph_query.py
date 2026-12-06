#!/usr/bin/env python3
"""Path queries over the wikilink graph.

Exposes three traversal primitives as subcommands. Walks the wikilink
graph (undirected: inbound + outbound treated as one edge per pair).
Imports build_graph from graph_analyzer; shares the same parser so any
build_graph improvement (e.g., the future `include_typed_edges` flag for
Tier-3 typed traversal) propagates here for free.

Pure stdlib — no external dependencies. (`retrieve` over a capped hub
imports hybrid_search lazily to rank neighbors by topic; without its
deps that falls back to BM25 inside hybrid_search, or to Jaccard here.)

Usage:
    python graph_query.py <wiki-root> path <slug-a> <slug-b> [--json]
    python graph_query.py <wiki-root> neighbors <slug> [--depth N] [--json]
    python graph_query.py <wiki-root> subgraph <slug> [--json]
    python graph_query.py <wiki-root> retrieve [<topic> | --topic-stdin] [--cap N]

Exit codes:
    0  ok (result printed; may be empty for disconnected/no-neighbors cases)
    2  invalid args / unknown slug / wiki root not found
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import defaultdict, deque
from pathlib import Path

from graph_analyzer import build_graph

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")


def _undirected_adjacency(
    nodes: set[str],
    outbound: dict[str, set[str]],
    inbound: dict[str, set[str]],
) -> dict[str, set[str]]:
    """Fold inbound + outbound into a single undirected adjacency map."""
    adj: dict[str, set[str]] = defaultdict(set)
    for n in nodes:
        adj[n] |= outbound.get(n, set())
        adj[n] |= inbound.get(n, set())
    return adj


def shortest_path(
    adj: dict[str, set[str]],
    start: str,
    end: str,
) -> list[str] | None:
    """BFS shortest path from start to end. Undirected.

    Returns the slug sequence including endpoints, or None if disconnected.
    Length 1 ([start]) when start == end.
    """
    if start == end:
        return [start]
    visited: dict[str, str | None] = {start: None}
    queue: deque[str] = deque([start])
    while queue:
        node = queue.popleft()
        for neighbor in sorted(adj.get(node, set())):
            if neighbor in visited:
                continue
            visited[neighbor] = node
            if neighbor == end:
                # reconstruct
                path: list[str] = [end]
                cur: str | None = node
                while cur is not None:
                    path.append(cur)
                    cur = visited[cur]
                path.reverse()
                return path
            queue.append(neighbor)
    return None


def neighbors_within(
    adj: dict[str, set[str]],
    start: str,
    depth: int,
) -> list[tuple[str, int]]:
    """BFS from start; return (slug, hop_distance) for nodes within depth.

    Excludes start itself. Sorted by (depth asc, slug asc).
    """
    if depth < 1:
        return []
    distances: dict[str, int] = {start: 0}
    queue: deque[str] = deque([start])
    while queue:
        node = queue.popleft()
        d = distances[node]
        if d >= depth:
            continue
        for neighbor in adj.get(node, set()):
            if neighbor in distances:
                continue
            distances[neighbor] = d + 1
            queue.append(neighbor)
    result = [(slug, d) for slug, d in distances.items() if slug != start]
    result.sort(key=lambda pair: (pair[1], pair[0]))
    return result


def subgraph_around(
    adj: dict[str, set[str]],
    start: str,
) -> tuple[list[str], list[tuple[str, str]]]:
    """Return the connected-component subgraph containing start.

    Returns (sorted_slugs, sorted_edges) where each edge is (a, b) with a < b
    to avoid double-counting in undirected representation.
    """
    component: set[str] = set()
    queue: deque[str] = deque([start])
    while queue:
        node = queue.popleft()
        if node in component:
            continue
        component.add(node)
        for neighbor in adj.get(node, set()):
            if neighbor not in component:
                queue.append(neighbor)
    edges: set[tuple[str, str]] = set()
    for node in component:
        for neighbor in adj.get(node, set()):
            if neighbor in component:
                a, b = sorted((node, neighbor))
                edges.add((a, b))
    return sorted(component), sorted(edges)


def _resolve_slug(slug: str, nodes: set[str]) -> str:
    """Strip a `[[…]]` or trailing `.md` if present; return as-is otherwise."""
    s = slug.strip()
    if s.startswith("[[") and s.endswith("]]"):
        s = s[2:-2]
    if s.endswith(".md"):
        s = s[:-3]
    return s


def _check_slugs(slugs: list[str], nodes: set[str]) -> int:
    missing = [s for s in slugs if s not in nodes]
    if missing:
        print(
            f"error: slug(s) not found in wiki: {', '.join(missing)}",
            file=sys.stderr,
        )
        return 2
    return 0


def cmd_path(args: argparse.Namespace) -> int:
    nodes, outbound, inbound = build_graph(args.wiki_root)
    src = _resolve_slug(args.source, nodes)
    dst = _resolve_slug(args.target, nodes)
    rc = _check_slugs([src, dst], nodes)
    if rc:
        return rc
    adj = _undirected_adjacency(nodes, outbound, inbound)
    t0 = time.monotonic()
    path = shortest_path(adj, src, dst)
    duration_ms = int((time.monotonic() - t0) * 1000)
    result = {
        "op": "path",
        "source": src,
        "target": dst,
        "path": path,
        "hops": (len(path) - 1) if path else None,
        "connected": path is not None,
        "duration_ms": duration_ms,
    }
    if args.json:
        print(json.dumps(result, indent=2))
        return 0
    if not path:
        print(f"No path found from [[{src}]] to [[{dst}]] (disconnected components).")
        return 0
    print(f"Path from [[{src}]] to [[{dst}]] ({result['hops']} hops):")
    for i, slug in enumerate(path):
        prefix = "  " if i == 0 else "    → "
        print(f"{prefix}[[{slug}]]")
    return 0


def cmd_neighbors(args: argparse.Namespace) -> int:
    nodes, outbound, inbound = build_graph(args.wiki_root)
    slug = _resolve_slug(args.slug, nodes)
    rc = _check_slugs([slug], nodes)
    if rc:
        return rc
    adj = _undirected_adjacency(nodes, outbound, inbound)
    t0 = time.monotonic()
    pairs = neighbors_within(adj, slug, args.depth)
    duration_ms = int((time.monotonic() - t0) * 1000)
    by_depth: dict[int, list[str]] = defaultdict(list)
    for s, d in pairs:
        by_depth[d].append(s)
    result = {
        "op": "neighbors",
        "slug": slug,
        "depth": args.depth,
        "total": len(pairs),
        "by_depth": {str(d): by_depth[d] for d in sorted(by_depth)},
        "duration_ms": duration_ms,
    }
    if args.json:
        print(json.dumps(result, indent=2))
        return 0
    print(f"Neighbors of [[{slug}]] (depth {args.depth}): {len(pairs)} pages")
    if not pairs:
        print("(no neighbors within depth)")
        return 0
    print()
    for d in sorted(by_depth):
        slugs = by_depth[d]
        print(f"Depth {d} ({len(slugs)} pages):")
        for s in slugs:
            print(f"  - [[{s}]]")
        print()
    return 0


def cmd_subgraph(args: argparse.Namespace) -> int:
    nodes, outbound, inbound = build_graph(args.wiki_root)
    slug = _resolve_slug(args.slug, nodes)
    rc = _check_slugs([slug], nodes)
    if rc:
        return rc
    adj = _undirected_adjacency(nodes, outbound, inbound)
    t0 = time.monotonic()
    pages, edges = subgraph_around(adj, slug)
    duration_ms = int((time.monotonic() - t0) * 1000)
    result = {
        "op": "subgraph",
        "slug": slug,
        "page_count": len(pages),
        "edge_count": len(edges),
        "pages": pages,
        "edges": [list(e) for e in edges],
        "duration_ms": duration_ms,
    }
    if args.json:
        print(json.dumps(result, indent=2))
        return 0
    print(
        f"Subgraph reachable from [[{slug}]]: "
        f"{len(pages)} pages, {len(edges)} edges"
    )
    print()
    print("Pages:")
    for p in pages:
        print(f"  - [[{p}]]")
    print()
    if edges:
        print(f"Edges ({len(edges)} undirected):")
        # Show a sample if very large
        sample = edges if len(edges) <= 40 else edges[:40]
        for a, b in sample:
            print(f"  [[{a}]] — [[{b}]]")
        if len(edges) > 40:
            print(f"  … ({len(edges) - 40} more)")
    return 0


FULL_TIER = 15  # ranks 1..15 read in full (the Shape B s144 cutoff, shared)


# Survey read-set weights (s155): a survey wants coverage per page read, so
# aggregators (which cite many sources) beat single sources and person stubs.
# Another topic's coverage report is an audit, not material, so it sinks.
TYPE_WEIGHT = {"syntheses": 1.0, "comparisons": 1.0, "concepts": 1.0, "sources": 0.6, "entities": 0.5}
DEFAULT_WEIGHT = 0.5
COVERAGE_REPORT_WEIGHT = 0.3


def _jaccard_scores(adj: dict[str, set[str]], anchor: str, neighbors: list[str]) -> dict[str, float]:
    """Jaccard overlap of each neighbor's adjacency with the anchor's.

    Overlap penalizes generic hubs (large union), so pages that share the
    anchor's neighborhood score highest.
    """
    a = adj.get(anchor, set())
    out = {}
    for s in neighbors:
        union = a | adj.get(s, set())
        out[s] = len(a & adj.get(s, set())) / len(union) if union else 0.0
    return out


def _type_weight(wiki_root: Path, rel_path: str | None) -> float:
    """Weight by page type (its type dir); coverage reports get the floor."""
    if not rel_path:
        return DEFAULT_WEIGHT
    parts = Path(rel_path).parts
    w = TYPE_WEIGHT.get(parts[1], DEFAULT_WEIGHT) if len(parts) > 2 else DEFAULT_WEIGHT
    if w > COVERAGE_REPORT_WEIGHT and parts[1:2] == ("syntheses",):
        try:
            from frontmatter import parse_frontmatter
            fm = parse_frontmatter((wiki_root / rel_path).read_text(encoding="utf-8"))
            if fm.get("subtype") == "coverage-report":
                return COVERAGE_REPORT_WEIGHT
        except OSError:
            pass
    return w


def _anchor_title(wiki_root: Path, path: str | None, slug: str) -> str:
    if path:
        try:
            from frontmatter import parse_frontmatter
            title = parse_frontmatter((wiki_root / path).read_text(encoding="utf-8")).get("title")
            if isinstance(title, str) and title.strip():
                return title.strip()
        except OSError:
            pass
    return slug.replace("-", " ")


def rank_neighbors(
    wiki_root: Path,
    adj: dict[str, set[str]],
    anchor: str,
    neighbors: list[str],
    queries: list[str],
    method: str = "auto",
    slug_to_path: dict[str, str] | None = None,
) -> tuple[list[str], str]:
    """Rank an anchor's neighbors for a survey read set.

    Score = relevance x type weight (TYPE_WEIGHT). Relevance for
    `auto`/`hybrid` is the hybrid_search score of the topic over the whole
    corpus (no top-k cut before fusion, so no [Search depth] truncation);
    for `jaccard` it is neighborhood overlap. Ties: Jaccard, then slug.
    Returns (ranked, ranked_by): the search mode (`hybrid` / `hybrid_zvec`
    / `bm25_only`) or `jaccard`. `auto` falls back to Jaccard if the search
    can't run; `hybrid` raises instead.
    """
    jac = _jaccard_scores(adj, anchor, neighbors)
    relevance, ranked_by = jac, "jaccard"
    if method != "jaccard":
        try:
            import contextlib
            import io
            from hybrid_search import search
            with contextlib.redirect_stdout(io.StringIO()):  # keep our stdout parseable
                result = search(wiki_root, queries, top_k=100_000)
            wanted = set(neighbors)
            relevance = {}
            for r in result.get("results", []):
                if r.get("slug") in wanted and r["slug"] not in relevance:
                    relevance[r["slug"]] = float(r.get("score") or 0.0)
            ranked_by = str(result.get("search_mode") or "hybrid")
        except Exception:
            if method == "hybrid":
                raise
    paths = slug_to_path or {}
    weight = {s: _type_weight(wiki_root, paths.get(s)) for s in neighbors}
    ranked = sorted(neighbors, key=lambda s: (-relevance.get(s, 0.0) * weight[s], -jac[s], s))
    return ranked, ranked_by


def cmd_retrieve(args: argparse.Namespace) -> int:
    """Topic -> page set for /wiki-summarize (and /wiki-ask routing).

    If the topic resolves to an existing slug: `SHAPE_A <slug> <n_pages>
    <inbound_count>`, then one wiki-relative path per page, anchor first.
    `n_pages` is the anchor plus its neighbors within --depth hops. The
    anchor's own coverage report (`<slug>-coverage`, which a re-run
    overwrites) is left out of the read set.

    Up to --cap pages: every page, neighbors by (hop, slug). Above the cap
    (s155, [Hub survey cap]): neighbors ranked by topic relevance x page
    type (rank_neighbors), then `# RANKED_BY <mode>`, the anchor + ranks 2..15,
    `# SKIM`, ranks 16..cap, and `# BEYOND_CAP <n>: slug, …` for the rest
    (listed, not read). Otherwise `SHAPE_B` (caller falls back to hybrid
    search). Topic comes from argv or, with --topic-stdin, from stdin
    verbatim (no shell escaping needed).
    """
    raw = sys.stdin.read() if args.topic_stdin else (args.topic or "")
    nodes, outbound, inbound = build_graph(args.wiki_root)
    slug = _resolve_slug(raw, nodes)
    if slug not in nodes:  # "Agent Memory Systems" -> agent-memory-systems
        import re
        kebab = re.sub(r"[^a-z0-9]+", "-", slug.lower()).strip("-")
        slug = kebab if kebab in nodes else slug
    if slug not in nodes:
        print("SHAPE_B")
        return 0
    from constants import PAGE_TYPES
    slug_to_path: dict[str, str] = {}
    for page_type in PAGE_TYPES:
        type_dir = args.wiki_root / "pages" / page_type
        if type_dir.is_dir():
            for md in type_dir.glob("*.md"):
                slug_to_path[md.stem] = f"pages/{page_type}/{md.name}"
    adj = _undirected_adjacency(nodes, outbound, inbound)
    own_report = f"{slug}-coverage"
    neighbors = [s for s, _ in neighbors_within(adj, slug, args.depth) if s != own_report]
    n_pages = 1 + len(neighbors)
    print("SHAPE_A", slug, n_pages, len(inbound.get(slug, set())))
    path = lambda s: slug_to_path.get(s, f"# UNRESOLVED:{s}")  # noqa: E731
    if args.cap <= 0 or n_pages <= args.cap:
        for s in [slug] + neighbors:
            print(path(s))
        return 0
    title = _anchor_title(args.wiki_root, slug_to_path.get(slug), slug)
    queries = [title]
    topic = raw.strip().strip("[]").strip()
    if topic and topic.lower() not in {title.lower(), slug}:
        queries.append(topic)
    ranked, ranked_by = rank_neighbors(args.wiki_root, adj, slug, neighbors, queries, args.rank, slug_to_path)
    full = min(FULL_TIER, args.cap) - 1  # the anchor takes rank 1
    skim = args.cap - 1 - full
    print(f"# RANKED_BY {ranked_by}")
    for s in [slug] + ranked[:full]:
        print(path(s))
    if skim > 0:
        print("# SKIM")
        for s in ranked[full:full + skim]:
            print(path(s))
    rest = ranked[full + skim:]
    print(f"# BEYOND_CAP {len(rest)}: " + ", ".join(rest))
    return 0


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Run path / neighbors / subgraph queries over the wikilink graph"
    )
    p.add_argument("wiki_root", type=Path, help="Path to the wiki root")
    sub = p.add_subparsers(dest="op", required=True, metavar="OP")

    json_flag_kwargs = dict(action="store_true", help="Emit JSON instead of human format")

    sp_path = sub.add_parser("path", help="Shortest path between two slugs")
    sp_path.add_argument("source")
    sp_path.add_argument("target")
    sp_path.add_argument("--json", **json_flag_kwargs)
    sp_path.set_defaults(func=cmd_path)

    sp_neigh = sub.add_parser("neighbors", help="Pages within N hops of a slug")
    sp_neigh.add_argument("slug")
    sp_neigh.add_argument(
        "--depth",
        type=int,
        default=1,
        help=(
            "Hop limit (default 1). Default chosen for dense wikis where depth=2 "
            "from a hub commonly reaches most of the graph (e.g., agent-harness at "
            "106 inbound: depth-1 → 120 pages, depth-2 → 350/363). Pass --depth 2 or 3 "
            "for wider neighborhoods."
        ),
    )
    sp_neigh.add_argument("--json", **json_flag_kwargs)
    sp_neigh.set_defaults(func=cmd_neighbors)

    sp_sub = sub.add_parser("subgraph", help="Connected component containing a slug")
    sp_sub.add_argument("slug")
    sp_sub.add_argument("--json", **json_flag_kwargs)
    sp_sub.set_defaults(func=cmd_subgraph)

    sp_ret = sub.add_parser("retrieve", help="Topic -> SHAPE_A page paths (slug match) or SHAPE_B")
    sp_ret.add_argument("topic", nargs="?", default=None)
    sp_ret.add_argument("--topic-stdin", action="store_true", help="Read the topic verbatim from stdin")
    sp_ret.add_argument("--depth", type=int, default=1, help="Hop limit (default 1)")
    sp_ret.add_argument(
        "--cap", type=int, default=25,
        help="Read-set cap (default 25, the Shape B top-k; 0 = no cap). Above it, neighbors are "
             "ranked by topic and split into full (ranks 1-15) / skim / beyond-cap tiers.",
    )
    sp_ret.add_argument(
        "--rank", choices=["auto", "hybrid", "jaccard"], default="auto",
        help="Ranking above the cap: auto = hybrid search, Jaccard if it can't run (default)",
    )
    sp_ret.set_defaults(func=cmd_retrieve)

    return p.parse_args(argv)


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    wiki_root: Path = args.wiki_root.resolve()
    if not (wiki_root / "CLAUDE.md").is_file():
        print(
            f"error: {wiki_root} does not look like a wiki root (no CLAUDE.md)",
            file=sys.stderr,
        )
        return 2
    args.wiki_root = wiki_root
    if hasattr(args, "depth") and args.depth < 1:
        print("error: --depth must be >= 1", file=sys.stderr)
        return 2
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
