"""Tests for `graph_query.py retrieve` — the Shape A read-set cap ([Hub survey cap], s155).

Pins: at or under the cap the output is unchanged (anchor, then neighbors by
hop and slug, no markers); the anchor's own `<slug>-coverage` report is left
out of the read set; above the cap the neighbors are ranked and split into
anchor + ranks 2..15, `# SKIM` ranks 16..cap and a `# BEYOND_CAP <n>:` slug
list; `--cap 0` disables the cap; the hybrid ranking is honored with unscored
neighbors appended in Jaccard order; relevance is weighted by page type
(aggregators over sources over entities, other coverage reports last);
`auto` falls back to Jaccard when the search can't run.

Run:  python run_tests.py   (from the tests dir; or run this file directly)
"""

import io
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path


def _scripts_dir() -> Path:
    here = Path(__file__).resolve()
    for cand in (here.parents[2] / "wiki-forge" / "scripts", here.parents[1] / "scripts"):
        if cand.is_dir():
            return cand
    raise RuntimeError(f"cannot locate helper-scripts dir from {here}")


sys.path.insert(0, str(_scripts_dir()))
import graph_query  # noqa: E402
from graph_analyzer import build_graph  # noqa: E402


def _page(wiki: Path, kind: str, slug: str, links: list[str]) -> None:
    d = wiki / "pages" / kind
    d.mkdir(parents=True, exist_ok=True)
    body = " ".join(f"[[{s}]]" for s in links)
    (d / f"{slug}.md").write_text(
        f'---\ntitle: "{slug.replace("-", " ").title()}"\ntype: concept\n---\n\n# {slug}\n\n{body}\n',
        encoding="utf-8",
    )


def make_wiki(root: Path, n_neighbors: int) -> Path:
    """A hub linking to n00..n{N-1}; n00..n04 also link to each other (high overlap)."""
    wiki = root / "wiki"
    wiki.mkdir()
    (wiki / "CLAUDE.md").write_text("schema\n", encoding="utf-8")
    names = [f"n{i:02d}" for i in range(n_neighbors)]
    _page(wiki, "concepts", "hub", names + ["hub-coverage"])
    clique = names[:5]
    for n in names:
        _page(wiki, "concepts", n, ["hub"] + ([c for c in clique if c != n] if n in clique else []))
    _page(wiki, "syntheses", "hub-coverage", ["hub"] + names)
    return wiki


def run(wiki: Path, *extra: str) -> list[str]:
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = graph_query.main([str(wiki), "retrieve", "hub", *extra])
    assert code == 0
    return buf.getvalue().splitlines()


class TestRetrieveCap(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_under_cap_unchanged_and_own_report_excluded(self):
        wiki = make_wiki(self.root, 10)
        lines = run(wiki, "--rank", "jaccard")
        self.assertEqual(lines[0].split()[:3], ["SHAPE_A", "hub", "11"])
        self.assertEqual(lines[1], "pages/concepts/hub.md")
        self.assertEqual(lines[2:], [f"pages/concepts/n{i:02d}.md" for i in range(10)])
        self.assertFalse(any("hub-coverage" in ln for ln in lines))
        self.assertFalse(any(ln.startswith("#") for ln in lines))

    def test_over_cap_tiers(self):
        wiki = make_wiki(self.root, 40)  # 41 pages > 25
        lines = run(wiki, "--rank", "jaccard")
        self.assertEqual(lines[0].split()[:3], ["SHAPE_A", "hub", "41"])
        self.assertEqual(lines[1], "# RANKED_BY jaccard")
        skim_at = lines.index("# SKIM")
        full = lines[2:skim_at]
        self.assertEqual(len(full), 15)
        self.assertEqual(full[0], "pages/concepts/hub.md")
        # the clique shares the hub's neighborhood, so it outranks the rest
        self.assertEqual(full[1:6], [f"pages/concepts/n{i:02d}.md" for i in range(5)])
        skim = lines[skim_at + 1:-1]
        self.assertEqual(len(skim), 10)
        beyond = lines[-1]
        self.assertTrue(beyond.startswith("# BEYOND_CAP 16: "), beyond)
        listed = beyond.split(": ", 1)[1].split(", ")
        self.assertEqual(len(listed), 16)
        read = {Path(p).stem for p in full + skim}
        self.assertEqual(len(read | set(listed)), 41)
        self.assertNotIn("hub-coverage", read | set(listed))

    def test_cap_zero_disables(self):
        wiki = make_wiki(self.root, 40)
        lines = run(wiki, "--cap", "0", "--rank", "jaccard")
        self.assertEqual(len(lines), 42)
        self.assertFalse(any(ln.startswith("#") for ln in lines))


class TestRankNeighbors(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.wiki = make_wiki(Path(self._tmp.name), 8)
        nodes, out, inb = build_graph(self.wiki)
        self.adj = graph_query._undirected_adjacency(nodes, out, inb)
        self.neighbors = [f"n{i:02d}" for i in range(8)]
        self._saved = sys.modules.get("hybrid_search")

    def tearDown(self):
        if self._saved is None:
            sys.modules.pop("hybrid_search", None)
        else:
            sys.modules["hybrid_search"] = self._saved
        self._tmp.cleanup()

    def _fake_search(self, fn) -> None:
        mod = types.ModuleType("hybrid_search")
        mod.search = fn
        sys.modules["hybrid_search"] = mod

    def test_hybrid_order_then_jaccard_tail(self):
        def search(wiki_root, queries, top_k=5):
            print("noise on stdout")  # must not leak into retrieve's output
            return {"search_mode": "hybrid",
                    "results": [{"slug": "n07", "score": 0.9}, {"slug": "other", "score": 0.8},
                                {"slug": "n06", "score": 0.5}]}
        self._fake_search(search)
        buf = io.StringIO()
        with redirect_stdout(buf):
            ranked, mode = graph_query.rank_neighbors(self.wiki, self.adj, "hub", self.neighbors, ["Hub"])
        self.assertEqual(buf.getvalue(), "")
        self.assertEqual(mode, "hybrid")
        self.assertEqual(ranked[:2], ["n07", "n06"])
        self.assertEqual(ranked[2:7], ["n00", "n01", "n02", "n03", "n04"])
        self.assertEqual(sorted(ranked), self.neighbors)

    def test_auto_falls_back_to_jaccard(self):
        def search(*a, **k):
            raise RuntimeError("no index")
        self._fake_search(search)
        ranked, mode = graph_query.rank_neighbors(self.wiki, self.adj, "hub", self.neighbors, ["Hub"])
        self.assertEqual(mode, "jaccard")
        self.assertEqual(ranked[:5], ["n00", "n01", "n02", "n03", "n04"])
        with self.assertRaises(RuntimeError):
            graph_query.rank_neighbors(self.wiki, self.adj, "hub", self.neighbors, ["Hub"], "hybrid")

    def test_type_weights(self):
        # n05 is a source (0.8 x 0.6 = 0.48), n06 an entity (0.9 x 0.5 = 0.45),
        # n07 a concept (0.5); "rep" is another topic's coverage report (0.99 x 0.3).
        paths = {f"n{i:02d}": f"pages/concepts/n{i:02d}.md" for i in range(8)}
        paths.update(n05="pages/sources/n05.md", n06="pages/entities/n06.md",
                     rep="pages/syntheses/rep.md")
        d = self.wiki / "pages" / "syntheses"
        d.mkdir(parents=True, exist_ok=True)
        (d / "rep.md").write_text('---\ntitle: "R"\ntype: synthesis\nsubtype: coverage-report\n---\n',
                                  encoding="utf-8")
        self._fake_search(lambda *a, **k: {"search_mode": "hybrid", "results": [
            {"slug": "rep", "score": 0.99}, {"slug": "n06", "score": 0.9},
            {"slug": "n05", "score": 0.8}, {"slug": "n07", "score": 0.5}]})
        ranked, _ = graph_query.rank_neighbors(self.wiki, self.adj, "hub", self.neighbors + ["rep"],
                                               ["Hub"], slug_to_path=paths)
        self.assertEqual(ranked[:4], ["n07", "n05", "n06", "rep"])


if __name__ == "__main__":
    unittest.main()
