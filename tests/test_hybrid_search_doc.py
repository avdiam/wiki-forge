"""Tests for how `hybrid_search.py` builds and caches the indexed doc text ([Retrieval misses], s151).

Pins: the body slice starts after the frontmatter (hub pages' `sources:`
paths must not fill it); the title is indexed twice as a field boost; the
embedding cache re-embeds a page when its doc text changes even though its
mtime didn't, and reuses the entry when neither changed.

Run:  python run_tests.py   (from the tests dir; or run this file directly)
"""

import sys
import tempfile
import unittest
from pathlib import Path


def _scripts_dir() -> Path:
    here = Path(__file__).resolve()
    for cand in (here.parents[2] / "wiki-forge" / "scripts", here.parents[1] / "scripts"):
        if cand.is_dir():
            return cand
    raise RuntimeError(f"cannot locate helper-scripts dir from {here}")


sys.path.insert(0, str(_scripts_dir()))
import hybrid_search  # noqa: E402

PAGE = """---
title: "Agent Harness"
summary: "The runtime around a model."
tags: [harness, agents]
aliases: [agent-runtime]
sources:
  - vault/Web Articles/2026-04-01-some-long-source-path.md
  - vault/Web Articles/2026-04-02-another-long-source-path.md
---

# Agent Harness

## Definition
The harness is everything around the model.
"""


class PageBodyTests(unittest.TestCase):
    def test_strips_frontmatter(self):
        body = hybrid_search._page_body(PAGE)
        self.assertTrue(body.startswith("\n# Agent Harness"))
        self.assertNotIn("vault/Web Articles", body)

    def test_no_frontmatter_returns_text(self):
        self.assertEqual(hybrid_search._page_body("# Plain\ntext"), "# Plain\ntext")

    def test_unterminated_frontmatter_returns_text(self):
        self.assertEqual(hybrid_search._page_body("---\ntitle: x\n"), "---\ntitle: x\n")


class BuildDocTextTests(unittest.TestCase):
    def setUp(self):
        fm = hybrid_search._parse_frontmatter(PAGE)
        self.doc = hybrid_search.build_doc_text(fm, PAGE, "agent-harness")

    def test_title_twice_then_fields(self):
        self.assertTrue(self.doc.startswith("Agent Harness. Agent Harness. The runtime around a model."))
        self.assertIn("harness agents agent-runtime", self.doc)

    def test_body_prose_in_sources_out(self):
        self.assertIn("everything around the model", self.doc)
        self.assertNotIn("some-long-source-path", self.doc)
        self.assertNotIn("\n", self.doc)

    def test_body_capped(self):
        long_page = PAGE + "x" * (hybrid_search.MAX_BODY_CHARS * 3)
        fm = hybrid_search._parse_frontmatter(long_page)
        doc = hybrid_search.build_doc_text(fm, long_page, "agent-harness")
        self.assertLess(len(doc), hybrid_search.MAX_BODY_CHARS + 200)


class _Vec:
    def __init__(self, v):
        self.v = v

    def tolist(self):
        return self.v


class EmbeddingCacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.wiki = Path(self.tmp.name)
        self.calls = []
        self._orig = hybrid_search._embed

        def fake_embed(texts, tokenizer, session):
            self.calls.extend(texts)
            return [_Vec([float(len(t))]) for t in texts]

        hybrid_search._embed = fake_embed
        self.meta = [{"path": "pages/concepts/a.md", "mtime": 100.0}]

    def tearDown(self):
        hybrid_search._embed = self._orig
        self.tmp.cleanup()

    def _run(self, text):
        return hybrid_search._cached_embeddings([text], self.meta, self.wiki, None, None)

    def test_reuse_when_unchanged(self):
        self._run("doc one")
        self._run("doc one")
        self.assertEqual(self.calls, ["doc one"])

    def test_reembed_when_text_changes_same_mtime(self):
        self._run("doc one")
        emb = self._run("doc one, rebuilt differently")
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(emb, [[float(len("doc one, rebuilt differently"))]])

    def test_legacy_entry_without_hash_reembeds(self):
        import json
        (self.wiki / ".meta").mkdir()
        (self.wiki / ".meta" / "embeddings_cache.json").write_text(
            json.dumps({"pages/concepts/a.md": {"mtime": 100.0, "embedding": [0.0]}}), encoding="utf-8")
        self._run("doc one")
        self.assertEqual(self.calls, ["doc one"])


class TopKPrefixTests(unittest.TestCase):
    """`--top-k` only cuts the fused list; it never changes the order (s157).

    Each ranker scores the whole corpus before RRF fusion, so the top 2 must
    equal the first 2 of a deeper call. s153 suspected otherwise; a replay of
    its query on the pre-s153 snapshot showed the same order at K=5 and K=25.
    """

    TOPICS = [
        ("alpha", "Rollback on lint", "lint rollback transactional commit revert"),
        ("beta", "Hash-pinned claims", "content hash claim anchor pinning drift"),
        ("gamma", "Diff-scoped maintenance", "git diff incremental update lint"),
        ("delta", "Log rollups", "operation log weekly rollup summary"),
        ("eps", "Unrelated cooking", "pasta sauce garlic basil tomato"),
        ("zeta", "Lint config", "lint rules config rollback threshold"),
    ]

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.wiki = Path(self.tmp.name)
        concepts = self.wiki / "pages" / "concepts"
        concepts.mkdir(parents=True)
        for slug, title, body in self.TOPICS:
            (concepts / f"{slug}.md").write_text(
                f'---\ntitle: "{title}"\nsummary: "{body}"\n---\n\n# {title}\n\n{body} {body}\n',
                encoding="utf-8")
        self._semantic = hybrid_search.HAS_SEMANTIC
        hybrid_search.HAS_SEMANTIC = False  # deterministic BM25 path, no model

    def tearDown(self):
        hybrid_search.HAS_SEMANTIC = self._semantic
        self.tmp.cleanup()

    def _slugs(self, queries, k):
        return [r["slug"] for r in hybrid_search.search(self.wiki, queries, top_k=k)["results"]]

    def test_single_query_prefix(self):
        q = "lint rollback"
        self.assertEqual(self._slugs(q, 2), self._slugs(q, 6)[:2])

    def test_multi_query_rrf_prefix(self):
        qs = ["lint rollback", "revert commits when lint regresses", "content hash anchors"]
        self.assertEqual(self._slugs(qs, 2), self._slugs(qs, 6)[:2])


if __name__ == "__main__":
    unittest.main()
