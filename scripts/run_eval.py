#!/usr/bin/env python3
"""Retrieval-quality eval harness: score hybrid_search against a labeled benchmark.

Each benchmark row is a question plus the slug(s) that should rank in the top
K. The runner replays every question through the production search path
(`hybrid_search.search()`, original query + stored variations, RRF-fused),
scores recall@K, recall@10, hit@K and MRR, and appends one row to
`<wiki>/.meta/eval_log.jsonl`. A drop of >= 10 points in recall@K against the
rolling median of earlier runs on the *same* benchmark content and search
code (`search_sha`, a fingerprint of hybrid_search.py) is flagged.

Benchmark: `<wiki>/.eval/benchmark.jsonl`, one JSON object per line:
    {"id": "q01", "query": "...", "variations": ["...", "..."],
     "expected": ["slug-a", "slug-b"], "category": "concept",
     "origin": "query_log | hand | s149", "note": "why these labels"}
`variations` and everything after `expected` are optional. Lines that are
blank or start with `//` are ignored.

Label staleness: an expected slug that no longer exists as a page (rename,
merge, delete) is reported as STALE and left out of scoring, never counted as
a miss. A question whose labels are all stale is skipped.

Search mode guard: the semantic deps live in the plugin's `pylib`, so callers
must prefix `PYTHONPATH="${CLAUDE_PLUGIN_DATA}/pylib"`. Without it search
silently degrades to BM25 and every score shifts. The runner refuses to log
a non-hybrid run (exit 2) unless `--allow-bm25` is passed; the mode is
recorded in each row and the regression baseline only compares like modes.

Usage:
    python run_eval.py <wiki-root>                 # score + append to eval_log
    python run_eval.py <wiki-root> --no-log        # score only
    python run_eval.py <wiki-root> --json          # machine-readable summary
    python run_eval.py <wiki-root> --no-variations # original query only
    python run_eval.py <wiki-root> --only q03,q07  # subset (never logged)

Exit codes: 0 = ran (check `regression.flag`), 1 = benchmark missing/invalid,
2 = search not in hybrid mode (pass --allow-bm25 to override).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import statistics
import subprocess
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

DEEP_K = 20          # how far down we look for MRR / recall@10 ranks
REGRESSION_POINTS = 10.0
BASELINE_WINDOW = 5  # rolling median over this many prior comparable rows
HYBRID_MODES = {"hybrid", "hybrid_zvec"}


# ---------------------------------------------------------------- loading

def benchmark_path(wiki_root: Path) -> Path:
    return wiki_root / ".eval" / "benchmark.jsonl"


def load_benchmark(path: Path) -> tuple[list[dict], list[str]]:
    """Return (rows, errors). Rows missing `id`/`query`/`expected` are errors."""
    rows: list[dict] = []
    errors: list[str] = []
    seen: set[str] = set()
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        s = line.strip()
        if not s or s.startswith("//"):
            continue
        try:
            row = json.loads(s)
        except json.JSONDecodeError as e:
            errors.append(f"line {n}: invalid JSON ({e.msg})")
            continue
        qid, query, expected = row.get("id"), row.get("query"), row.get("expected")
        if not qid or not isinstance(query, str) or not query.strip():
            errors.append(f"line {n}: needs non-empty `id` and `query`")
            continue
        if not isinstance(expected, list) or not expected or not all(isinstance(x, str) for x in expected):
            errors.append(f"line {n} ({qid}): `expected` must be a non-empty list of slugs")
            continue
        if qid in seen:
            errors.append(f"line {n}: duplicate id {qid}")
            continue
        seen.add(qid)
        rows.append(row)
    return rows, errors


def benchmark_sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:12]


def search_sha() -> str:
    """Fingerprint of the search code (hybrid_search.py bytes, EOL-normalized).

    The regression baseline only compares runs on the same search code: the
    check exists to catch drift from wiki growth, while a search change is
    judged by its own before/after runs.
    """
    src = Path(__file__).resolve().parent / "hybrid_search.py"
    try:
        data = src.read_bytes().replace(b"\r\n", b"\n")
    except OSError:
        return "unknown"
    return hashlib.sha256(data).hexdigest()[:12]


def page_slugs(wiki_root: Path) -> set[str]:
    pages = wiki_root / "pages"
    return {p.stem for p in pages.rglob("*.md")} if pages.is_dir() else set()


def load_log(log_path: Path) -> list[dict]:
    if not log_path.is_file():
        return []
    rows = []
    for line in log_path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return rows


# ---------------------------------------------------------------- scoring

def score_question(expected: list[str], ranked: list[str], existing: set[str], top_k: int) -> dict:
    """Score one question. `ranked` is the result slug list, best first."""
    valid = [s for s in expected if s in existing]
    stale = [s for s in expected if s not in existing]
    ranks = {s: (ranked.index(s) + 1 if s in ranked else None) for s in valid}
    if not valid:
        return {"ranks": {}, "stale": stale, "scored": False}
    found_k = sum(1 for r in ranks.values() if r is not None and r <= top_k)
    found_10 = sum(1 for r in ranks.values() if r is not None and r <= 10)
    hit_ranks = [r for r in ranks.values() if r is not None]
    first = min(hit_ranks) if hit_ranks else None
    return {
        "ranks": ranks,
        "stale": stale,
        "scored": True,
        "recall_k": found_k / len(valid),
        "recall_10": found_10 / len(valid),
        "hit_k": 1.0 if first is not None and first <= top_k else 0.0,
        "rr": 1.0 / first if first is not None else 0.0,
    }


def aggregate(scored: list[dict]) -> dict:
    live = [q for q in scored if q["scored"]]
    if not live:
        return {"recall_at_k": None, "recall_at_10": None, "hit_at_k": None, "mrr": None}

    def pct(key: str) -> float:
        return round(100.0 * sum(q[key] for q in live) / len(live), 1)

    return {
        "recall_at_k": pct("recall_k"),
        "recall_at_10": pct("recall_10"),
        "hit_at_k": pct("hit_k"),
        "mrr": round(sum(q["rr"] for q in live) / len(live), 3),
    }


def by_category(rows: list[dict], scored: list[dict]) -> dict:
    groups: dict[str, list[dict]] = {}
    for row, q in zip(rows, scored):
        if q["scored"]:
            groups.setdefault(row.get("category") or "uncategorized", []).append(q)
    return {
        cat: {"n": len(qs), "recall_at_k": round(100.0 * sum(q["recall_k"] for q in qs) / len(qs), 1)}
        for cat, qs in sorted(groups.items())
    }


def regression_check(prior: list[dict], sha: str, mode: str, top_k: int, current: float | None,
                     code_sha: str | None = None) -> dict:
    """Compare against the rolling median of comparable prior rows: same
    benchmark content, search code, mode, K, and variations on."""
    comparable = [
        r for r in prior
        if r.get("benchmark_sha") == sha and r.get("search_mode") == mode
        and r.get("search_sha") == code_sha
        and r.get("top_k") == top_k and r.get("variations", True) is True
        and isinstance(r.get("recall_at_k"), (int, float))
    ][-BASELINE_WINDOW:]
    if current is None or not comparable:
        return {"baseline_runs": len(comparable), "median": None, "delta": None, "flag": False}
    med = statistics.median(r["recall_at_k"] for r in comparable)
    delta = round(current - med, 1)
    return {"baseline_runs": len(comparable), "median": med, "delta": delta, "flag": delta <= -REGRESSION_POINTS}


def git_head(wiki_root: Path) -> str | None:
    try:
        out = subprocess.run(
            ["git", "-C", str(wiki_root), "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True, timeout=10,
        )
        return out.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


# ---------------------------------------------------------------- main

def run(args: argparse.Namespace) -> int:
    wiki_root = Path(args.wiki_root).resolve()
    bpath = Path(args.benchmark).resolve() if args.benchmark else benchmark_path(wiki_root)
    if not bpath.is_file():
        print(f"ERROR: benchmark not found: {bpath}", file=sys.stderr)
        return 1
    rows, errors = load_benchmark(bpath)
    if errors:
        for e in errors:
            print(f"ERROR: {e}", file=sys.stderr)
        return 1
    if args.only:
        wanted = {x.strip() for x in args.only.split(",") if x.strip()}
        rows = [r for r in rows if r["id"] in wanted]
    if not rows:
        print("ERROR: no benchmark questions to run", file=sys.stderr)
        return 1

    from hybrid_search import search  # deferred: heavy optional imports

    existing = page_slugs(wiki_root)
    scored: list[dict] = []
    modes: set[str] = set()
    backend, corpus = None, None
    for row in rows:
        queries = [row["query"]] + ([] if args.no_variations else list(row.get("variations") or []))
        res = search(wiki_root, queries if len(queries) > 1 else queries[0], top_k=DEEP_K)
        modes.add(res.get("search_mode") or "unknown")
        backend = res.get("dense_backend", backend)
        corpus = res.get("corpus_size", corpus)
        results = res.get("results") or []
        ranked = [r.get("slug") for r in results]
        q = score_question(row["expected"], ranked, existing, args.top_k)
        q["id"] = row["id"]
        q["top_score"] = results[0].get("score") if results else None
        q["top"] = ranked[: args.top_k]
        scored.append(q)

    mode = modes.pop() if len(modes) == 1 else "mixed"
    if mode not in HYBRID_MODES and not args.allow_bm25:
        print(
            f"ERROR: search ran in '{mode}' mode, not hybrid. Prefix the call with "
            'PYTHONPATH="${CLAUDE_PLUGIN_DATA}/pylib" (or pass --allow-bm25).',
            file=sys.stderr,
        )
        return 2

    metrics = aggregate(scored)
    sha = benchmark_sha(bpath)
    log_path = wiki_root / ".meta" / "eval_log.jsonl"
    code_sha = search_sha()
    reg = regression_check(load_log(log_path), sha, mode, args.top_k, metrics["recall_at_k"], code_sha) \
        if not args.no_variations else {"baseline_runs": 0, "median": None, "delta": None, "flag": False}
    stale = sorted({f"{q['id']}:{s}" for q in scored for s in q["stale"]})
    misses = [q["id"] for q in scored if q["scored"] and q["hit_k"] == 0.0]

    summary = {
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "commit": git_head(wiki_root),
        "benchmark_sha": sha,
        "search_sha": code_sha,
        "search_mode": mode,
        "dense_backend": backend,
        "corpus_size": corpus,
        "top_k": args.top_k,
        "variations": not args.no_variations,
        "n_questions": len(rows),
        "n_scored": sum(1 for q in scored if q["scored"]),
        **metrics,
        "by_category": by_category(rows, scored),
        "misses": misses,
        "stale_labels": stale,
        "regression": reg,
        "per_query": [
            {"id": q["id"], "ranks": q["ranks"], "top_score": q["top_score"]} for q in scored
        ],
    }

    logged = not (args.no_log or args.only)
    if logged:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(summary, ensure_ascii=False) + "\n")

    if args.json:
        print(json.dumps({**summary, "logged": logged}, indent=2, ensure_ascii=False))
        return 0

    print(f"Eval — {len(rows)} questions, mode {mode}/{backend}, corpus {corpus}, benchmark {sha}")
    for row, q in zip(rows, scored):
        if not q["scored"]:
            print(f"  {q['id']:<5} SKIP  all labels stale: {', '.join(q['stale'])}")
            continue
        mark = "ok  " if q["hit_k"] else "MISS"
        ranks = ", ".join(f"{s}@{r if r else '>' + str(DEEP_K)}" for s, r in q["ranks"].items())
        extra = f"  [stale: {', '.join(q['stale'])}]" if q["stale"] else ""
        print(f"  {q['id']:<5} {mark} R@{args.top_k}={q['recall_k']:.2f}  {ranks}{extra}")
    print(
        f"recall@{args.top_k} {metrics['recall_at_k']}  recall@10 {metrics['recall_at_10']}  "
        f"hit@{args.top_k} {metrics['hit_at_k']}  MRR {metrics['mrr']}"
    )
    if reg["median"] is None:
        print("Baseline: none comparable yet (new benchmark, search code or mode)")
    else:
        verdict = "REGRESSION" if reg["flag"] else "ok"
        print(f"Baseline: median {reg['median']} over {reg['baseline_runs']} runs, delta {reg['delta']:+} — {verdict}")
    if stale:
        print(f"Stale labels (fix the benchmark): {', '.join(stale)}")
    print("Logged to .meta/eval_log.jsonl" if logged else "Not logged")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("wiki_root")
    p.add_argument("--benchmark", help="benchmark file (default <wiki>/.eval/benchmark.jsonl)")
    p.add_argument("--top-k", type=int, default=5)
    p.add_argument("--no-variations", action="store_true", help="search the original query only")
    p.add_argument("--only", help="comma-separated question ids (never logged)")
    p.add_argument("--no-log", action="store_true")
    p.add_argument("--json", action="store_true")
    p.add_argument("--allow-bm25", action="store_true", help="score a non-hybrid run anyway")
    return run(p.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
